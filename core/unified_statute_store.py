"""
core/unified_statute_store.py

Single authoritative source-of-truth lookup API for Pakistani statutes.
Merges statute tables and versions into a unified in-memory and disk registry.
Every provision returns:
- act_code, act_name
- primary_num, canonical_id, title
- verbatim text (or explicit missing_reason)
- source_file, source_page, content_hash
- tier ('ingested_unreviewed' / 'reviewed' / 'disputed')
- status ('in_force' / 'repealed' / 'omitted')
- jurisdiction ('federal' / province)
- effective_from, effective_to
"""

import os
import json
import re
import logging
from typing import Dict, List, Any, Optional

from core.statute_text_clean import clean_statute_text

logger = logging.getLogger(__name__)

from core.statute_quote_policy import is_quote_verified

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUTES_V3_DIR = os.path.join(REPO_DIR, "data", "statutes_v3_staging")
STATUTES_V2_DIR = os.path.join(REPO_DIR, "data", "statutes_v2")
UNIFIED_DIR = STATUTES_V3_DIR if os.path.exists(STATUTES_V3_DIR) else STATUTES_V2_DIR
TABLES_DIR = os.path.join(REPO_DIR, "data", "statute_tables")
VERSIONS_DIR = os.path.join(REPO_DIR, "data", "statute_versions")
REVIEWS_DIR = os.path.join(REPO_DIR, "data", "reviews")

REPORT_PATH = os.path.join(REPO_DIR, "reports", "citation_reconciliation_report.json")
_CIT_ALIASES: Dict[str, str] = {}
if os.path.exists(REPORT_PATH):
    try:
        with open(REPORT_PATH, "r", encoding="utf-8") as _rf:
            _CIT_ALIASES = json.load(_rf).get("proposed_aliases", {})
    except Exception:
        pass

def review_file_present(canonical_id: str, content_hash: str) -> bool:
    """
    Order 1.14 - Item 6: Checks presence of review metadata file on disk.
    This was previously called verify_reviewed_tier but only checked disk presence.
    """
    review_file = os.path.join(REVIEWS_DIR, f"{canonical_id}.review.json")
    if not os.path.exists(review_file):
        return False
    try:
        import json
        with open(review_file, "r", encoding="utf-8") as rf:
            data = json.load(rf)
        return (
            str(data.get("canonical_id")).upper() == str(canonical_id).upper() and
            bool(data.get("reviewer_name")) and
            bool(data.get("review_date")) and
            str(data.get("record_content_hash")) == str(content_hash) and
            data.get("status") == "approved" and
            bool(data.get("cryptographic_signature"))
        )
    except Exception:
        return False

def verify_reviewed_tier(canonical_id: str, content_hash: str) -> bool:
    """
    Order 2.0 - Step 8: Cryptographic public-key signature verification for 'reviewed' tier with key pinning.
    The expected SHA-256 of the advocate public key must be supplied via ADVOCATE_PUBKEY_SHA256 env var.
    If unset or mismatched against data/reviews/advocate_public_key.pem, fails closed (returns False).
    """
    expected_pubkey_hash = os.environ.get("ADVOCATE_PUBKEY_SHA256")
    if not expected_pubkey_hash:
        return False

    review_file = os.path.join(REVIEWS_DIR, f"{canonical_id}.review.json")
    pub_key_file = os.path.join(REVIEWS_DIR, "advocate_public_key.pem")
    
    if not os.path.exists(review_file) or not os.path.exists(pub_key_file):
        return False
    try:
        with open(pub_key_file, "rb") as pf:
            pubkey_bytes = pf.read()

        import hashlib
        actual_pubkey_hash = hashlib.sha256(pubkey_bytes).hexdigest()
        if actual_pubkey_hash.lower() != expected_pubkey_hash.strip().lower():
            return False

        with open(review_file, "r", encoding="utf-8") as rf:
            data = json.load(rf)
        if str(data.get("canonical_id")).upper() != str(canonical_id).upper():
            return False
        if str(data.get("record_content_hash")) != str(content_hash):
            return False
        if data.get("status") != "approved":
            return False
        
        sig_hex = data.get("cryptographic_signature", "")
        if not sig_hex:
            return False
        sig_bytes = bytes.fromhex(sig_hex)

        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        
        public_key = serialization.load_pem_public_key(pubkey_bytes)
        
        # Payload verified is canonical_id + content_hash
        payload = f"{canonical_id}:{content_hash}".encode("utf-8")
        
        public_key.verify(
            sig_bytes,
            payload,
            padding.PKCS1v15(),
            hashes.SHA256()
        )
        return True
    except Exception:
        return False

# ---------------------------------------------------------------------------
# Shared parse of the statute JSON files.
# UnifiedStatuteStore and StatuteInjector both index every statute file. Parsing
# each file once and letting each consumer take shallow copies of the records keeps
# the large text strings in memory once (~150 MB saved on a 1 GB container), while
# each consumer's own edits to its records stay separate, exactly as before.
_STATUTE_PARSE_CACHE: Dict[str, Any] = {}
_STATUTE_PARSE_TAKEN: Dict[str, set] = {}
_STATUTE_PARSE_CONSUMERS = {"store", "injector"}
_STATUTE_PARSE_LOCK = __import__("threading").Lock()


def take_statute_file(path: str, consumer: str) -> Any:
    """Parsed JSON of one statute file, with every top-level record dict shallow-copied
    for `consumer`. The shared parse is dropped once both consumers have taken it."""
    key = os.path.abspath(str(path))
    with _STATUTE_PARSE_LOCK:
        data = _STATUTE_PARSE_CACHE.get(key)
        if data is None:
            with open(key, "r", encoding="utf-8") as f:
                data = json.load(f)
            _STATUTE_PARSE_CACHE[key] = data
        taken = _STATUTE_PARSE_TAKEN.setdefault(key, set())
        taken.add(consumer)
        if taken >= _STATUTE_PARSE_CONSUMERS:
            _STATUTE_PARSE_CACHE.pop(key, None)
            _STATUTE_PARSE_TAKEN.pop(key, None)
    return _copy_records(data)


def _copy_records(data: Any) -> Any:
    if isinstance(data, list):
        return [dict(r) if isinstance(r, dict) else r for r in data]
    if isinstance(data, dict):
        return {k: _copy_records(v) if isinstance(v, (list, dict)) else v for k, v in data.items()}
    return data



_TABLES_CACHE: Dict[str, Dict[str, Dict[str, Any]]] = {}


def _table_provision(cid: str) -> Optional[Dict[str, Any]]:
    """A provision from data/statute_tables/<ACT>.json, shaped like a store record."""
    m = re.match(r"^(.+?)_(?:SEC|ART|ORD|R|SCH)_", cid)
    if not m:
        return None
    act = m.group(1)
    if act not in _TABLES_CACHE:
        rows: Dict[str, Dict[str, Any]] = {}
        path = os.path.join(TABLES_DIR, f"{act}.json")
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for r in data if isinstance(data, list) else []:
                    if isinstance(r, dict) and r.get("canonical_id"):
                        rows[str(r["canonical_id"]).upper()] = r
        except Exception:
            rows = {}
        _TABLES_CACHE[act] = rows
    r = _TABLES_CACHE[act].get(cid) or _TABLES_CACHE[act].get(cid.replace("_A", "A"))
    if not r:
        # table ids write suffixed numbers with an underscore (ART_64_A); store ids do not (ART_64A)
        alt = re.sub(r"_(\d+)([A-Z])$", r"_\1_\2", cid)
        r = _TABLES_CACHE[act].get(alt)
    if not r:
        return None
    # empty placeholder rows are not provisions (unless they record an omission)
    if not str(r.get("text") or r.get("text_raw") or "").strip() and str(r.get("omitted", "")).lower() not in ("true", "1"):
        return None
    rec = dict(r)
    rec["canonical_id"] = cid
    rec["text"] = clean_statute_text(rec.get("text") or rec.get("text_raw") or "")
    rec["in_force"] = str(rec.get("in_force", True)).lower() not in ("false", "0")
    if str(rec.get("omitted", "")).lower() in ("true", "1"):
        rec["omitted"] = True
        rec["in_force"] = False
    rec["quoting_allowed"] = is_quote_verified(rec)
    return rec


def _overlay_table_review(rec: Dict[str, Any], cid: str) -> Dict[str, Any]:
    """Carry the reviewed tables' findings onto a store record: a provision the review marked
    disputed (e.g. FIO s.22, 'disputed - human check required') must be shown as disputed, and the
    page / content hash of the reviewed copy are kept for citation."""
    if rec.get("_table_overlay"):
        return rec
    rec["_table_overlay"] = True
    t = _table_provision(cid)
    if not t:
        return rec
    review = f"{t.get('tier') or ''} {t.get('verification_status') or ''}".lower()
    if "disputed" in review or str(t.get("is_disputed")).lower() == "true":
        rec["tier"] = "disputed"
        rec["is_disputed"] = True
        rec["quoting_allowed"] = False
    for k in ("content_hash", "source_page", "period", "trigger"):
        if not rec.get(k) and t.get(k):
            rec[k] = t[k]
    return rec


class UnifiedStatuteStore:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(UnifiedStatuteStore, cls).__new__(cls)
            cls._instance._loaded = False
            cls._instance._by_cid = {}
            cls._instance._by_act_num = {}
        return cls._instance

    def __init__(self):
        if not self._loaded:
            self.load()

    def load(self):
        """Loads all unified statutes into fast in-memory hash maps."""
        self._by_cid.clear()
        self._by_act_num.clear()

        # Order 2.0 Step 1: App must load ONLY data/statutes_v2 from now on.
        target_dir = UNIFIED_DIR
        if not os.path.exists(target_dir):
            self._loaded = True
            return

        for fname in os.listdir(target_dir):
            if not fname.endswith(".json"):
                continue
            act_code = fname.replace(".json", "")
            fpath = os.path.join(target_dir, fname)
            try:
                if True:  # parse is shared with StatuteInjector (see take_statute_file)
                    provisions = take_statute_file(fpath, "store")
                    if isinstance(provisions, dict):
                        for k in ["sections", "provisions", "data"]:
                            if k in provisions and isinstance(provisions[k], list):
                                provisions = provisions[k]
                                break
                    if not isinstance(provisions, list):
                        continue
                    
                    for r in provisions:
                        if not isinstance(r, dict):
                            continue
                        if isinstance(r.get("text"), str):
                            r["text"] = clean_statute_text(r["text"])
                        cid = r.get("canonical_id")
                        num = str(r.get("primary_num") or "").strip()
                        act = str(r.get("act_code") or act_code).upper()

                        if not cid and num:
                            cid = f"{act}_SEC_{num}"

                        # Unit type normalization
                        if not r.get("provision_type"):
                            if "_ART_" in (cid or "") or "article" in str(r.get("section", "")).lower() or "CONST" in act:
                                r["provision_type"] = "article"
                            elif "_ORD_" in (cid or ""):
                                r["provision_type"] = "order"
                            elif "_RULE_" in (cid or ""):
                                r["provision_type"] = "rule"
                            else:
                                r["provision_type"] = "section"

                        # Backward compatibility alias for text_layer_matched <-> page_verified
                        if "text_layer_matched" in r:
                            r["page_verified"] = r.get("text_layer_matched")
                        elif "page_verified" in r:
                            r["text_layer_matched"] = r.get("page_verified")

                        if cid:
                            if r.get("tier") == "reviewed":
                                if not verify_reviewed_tier(cid.upper(), r.get("content_hash", "")):
                                    r["tier"] = "disputed" if r.get("is_disputed") else "ingested_unreviewed"
                            # Quotable only if the text is verified (see core/statute_quote_policy.py)
                            r["quoting_allowed"] = is_quote_verified(r)
                            self._by_cid[cid.upper()] = r
                        if num:
                            norm_num = re.sub(r'[^A-Z0-9]', '', num.upper())
                            expected_root_cids = {f"{act}_SEC_{norm_num}", f"{act}_ART_{norm_num}", f"{act}_ORD_{norm_num}"}
                            if (act, norm_num) not in self._by_act_num or cid in expected_root_cids:
                                self._by_act_num[(act, norm_num)] = r
                                self._by_act_num[(act, num.upper())] = r
            except Exception as e:
                pass

        self._loaded = True

    def get_by_canonical_id(self, canonical_id: str) -> Optional[Dict[str, Any]]:
        if not self._loaded:
            self.load()
        if not canonical_id:
            return None
        cid_clean = canonical_id.strip().upper()
        if cid_clean in _CIT_ALIASES:
            cid_clean = _CIT_ALIASES[cid_clean]

        # Limitation Act fused footnote normalization (e.g. 257 -> 57, 264 -> 64, 228 -> 28)
        if "LIMITATION" in cid_clean:
            fused_map = {
                "252": "52", "253": "53", "257": "57", "259": "59",
                "261": "61", "263": "63", "264": "64", "266": "66",
                "267": "67", "268": "68", "269": "69", "270": "70",
                "271": "71", "276": "76", "277": "77", "278": "78",
                "279": "79", "280": "80", "228": "28"
            }
            m_fused = re.search(r'_(?:ART|SEC)_([0-9]+)', cid_clean)
            if m_fused and m_fused.group(1) in fused_map:
                clean_num = fused_map[m_fused.group(1)]
                unit_str = "SEC" if (m_fused.group(1) == "228" or "_SEC_" in cid_clean) else "ART"
                return self.get_by_canonical_id(f"LIMITATION_1908_{unit_str}_{clean_num}")
        res = self._by_cid.get(cid_clean)
        if res:
            return _overlay_table_review(res, cid_clean)

        # Check subsection variants: e.g. BENAMI_2017_SEC_4_2 -> BENAMI_2017_SEC_4
        m_base = re.match(r'^(.*_(?:SEC|ART|ORD)_[0-9A-Z]+)(?:_[0-9A-Za-z]+|-.*)?$', cid_clean)
        if m_base:
            base_cid = m_base.group(1)
            res = self._by_cid.get(base_cid)
            if res:
                return res

        # Fallback to the legacy provisions copied from Turso to R2
        try:
            from core.case_store import get_statute_provision
            t_prov = get_statute_provision(cid_clean)
            if not t_prov and m_base:
                t_prov = get_statute_provision(m_base.group(1))
            if t_prov:
                rec = {
                    "canonical_id": t_prov.get("canonical_id"),
                    "act_code": t_prov.get("act_code"),
                    "primary_num": t_prov.get("section_num"),
                    "title": t_prov.get("title"),
                    "text": clean_statute_text(t_prov.get("verbatim_text")),
                    "tier": t_prov.get("tier") or "unknown",
                    "in_force": bool(t_prov.get("in_force", 1)),
                }
                rec["quoting_allowed"] = is_quote_verified(rec)
                self._by_cid[cid_clean] = rec
                return rec
        except Exception:
            pass

        # Last: the reviewed statute tables (page-verified). Limitation Act Articles 80 and 182,
        # for example, exist only there.
        rec = _table_provision(cid_clean) or (_table_provision(m_base.group(1)) if m_base else None)
        if rec:
            self._by_cid[cid_clean] = rec
            return rec
        return None

    def get_provision(self, act_code: str, provision_num: str) -> Optional[Dict[str, Any]]:
        if not self._loaded:
            self.load()
        if not act_code or not provision_num:
            return None

        act_upper = act_code.strip().upper()
        alias_map = {
            "STAMP_ACT_1899": "STAMP_1899",
            "CONTRACT_ACT_1872": "CONTRACT_1872",
            "REGISTRATION_ACT_1908": "REGISTRATION_1908",
            "LIMITATION_ACT_1908": "LIMITATION_1908",
            "BENAMI_ACT_2017": "BENAMI_2017",
            "PARTITION_ACT_1893": "PARTITION_1893",
        }
        act_upper = alias_map.get(act_upper, act_upper)
        clean_num = str(provision_num).strip().upper()
        norm_num = re.sub(r'[^A-Z0-9]', '', clean_num)

        # 1. Direct lookup by (act, num)
        rec = self._by_act_num.get((act_upper, clean_num)) or self._by_act_num.get((act_upper, norm_num))
        if rec:
            return _overlay_table_review(rec, str(rec.get("canonical_id") or "").upper()) if rec.get("canonical_id") else rec

        # 2. Canonical ID variants
        # Check prefix hints in provision_num
        is_explicit_art = bool(re.search(r'\b(?:article|art)\b', str(provision_num), re.I)) or "_ART_" in clean_num
        is_explicit_sec = bool(re.search(r'\b(?:section|sec|s\.)\b', str(provision_num), re.I)) or "_SEC_" in clean_num
        
        cids_to_try = []
        if is_explicit_art or (act_upper == "LIMITATION_1908" and norm_num.isdigit() and int(norm_num) > 32):
            cids_to_try.extend([
                f"{act_upper}_ART_{clean_num}",
                f"{act_upper}_ART_{norm_num}",
                f"{act_upper}_SEC_{clean_num}",
                f"{act_upper}_SEC_{norm_num}"
            ])
        else:
            cids_to_try.extend([
                f"{act_upper}_SEC_{clean_num}",
                f"{act_upper}_SEC_{norm_num}",
                f"{act_upper}_ART_{clean_num}",
                f"{act_upper}_ART_{norm_num}"
            ])
        cids_to_try.append(f"{act_upper}_{clean_num}")
        for cid in cids_to_try:
            r = self._by_cid.get(cid)
            if r:
                return r

        # 3. Sub-section fallback e.g. 4_2 or 4(2) -> 4
        m_base_num = re.match(r'^([0-9]+[A-Za-z]*)', clean_num)
        if m_base_num and m_base_num.group(1) != clean_num:
            base_num = m_base_num.group(1)
            base_res = self.get_provision(act_upper, base_num)
            if base_res:
                return base_res

        # 4. Fallback to the legacy provisions copied from Turso to R2
        try:
            from core.case_store import get_statute_provision
            t_prov = get_statute_provision(f"{act_upper}_SEC_{clean_num}", act_code=act_upper)
            if not t_prov and m_base_num:
                t_prov = get_statute_provision(f"{act_upper}_SEC_{m_base_num.group(1)}", act_code=act_upper)
            if t_prov:
                rec = {
                    "canonical_id": t_prov.get("canonical_id"),
                    "act_code": t_prov.get("act_code"),
                    "primary_num": t_prov.get("section_num"),
                    "title": t_prov.get("title"),
                    "text": clean_statute_text(t_prov.get("verbatim_text")),
                    "tier": t_prov.get("tier") or "unknown",
                    "in_force": bool(t_prov.get("in_force", 1)),
                }
                rec["quoting_allowed"] = is_quote_verified(rec)
                self._by_cid[rec["canonical_id"]] = rec
                return rec
        except Exception:
            pass

        return None

# Singleton accessor
def get_unified_statute_store() -> UnifiedStatuteStore:
    return UnifiedStatuteStore()
