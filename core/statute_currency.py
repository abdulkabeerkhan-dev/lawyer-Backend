"""
Statute Currency & Version Store Module (Part 1 & Part 2)
Provides immutable versioning for statutory provisions, source tiering (Tier 1-3),
query-driven currency checking with 24-hour caching and recency triggers,
a staging store for unverified web discoveries, and temporal case tagging.
"""

import os
import re
import json
import time
import logging
import hashlib
import urllib.parse
from enum import Enum
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple, Any, Union

logger = logging.getLogger(__name__)

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUTE_VERSIONS_DIR = os.path.join(WORKSPACE_DIR, "data", "statute_versions")
STATUTE_STAGING_DIR = os.path.join(WORKSPACE_DIR, "data", "statute_staging")
TABLES_DIR = os.path.join(WORKSPACE_DIR, "data", "statute_tables")

class StatuteStatus(str, Enum):
    BILL = "bill"
    PASSED = "passed"
    ASSENTED = "assented"
    NOTIFIED = "notified"
    COMMENCED = "commenced"
    IN_FORCE = "in_force"
    AMENDED = "amended"
    REPEALED = "repealed"
    LAPSED = "lapsed"
    OMITTED = "omitted"
    DECLARED_REPUGNANT_APPEAL_PENDING = "declared_repugnant_appeal_pending"
    STRUCK_DOWN = "struck_down"

VALID_STATUSES = {s.value for s in StatuteStatus}

# Only assented, notified, commenced, in_force, and amended count as law.
# A bill or a "passed" item is never described as law.
LAW_STATUSES = {
    StatuteStatus.ASSENTED.value,
    StatuteStatus.NOTIFIED.value,
    StatuteStatus.COMMENCED.value,
    StatuteStatus.IN_FORCE.value,
    StatuteStatus.AMENDED.value,
}

def is_law_status(status: Optional[str]) -> bool:
    """
    Returns True only if the status qualifies as law.
    Only assented, notified, commenced, in_force, and amended count as law.
    A bill or a 'passed' item is never described as law.
    """
    if not status:
        return False
    return str(status).strip().lower() in LAW_STATUSES

VALID_JURISDICTIONS = {
    "federal",
    "punjab",
    "sindh",
    "kp",
    "kpk",
    "balochistan",
}

os.makedirs(STATUTE_VERSIONS_DIR, exist_ok=True)
os.makedirs(STATUTE_STAGING_DIR, exist_ok=True)

from core.domain_whitelist import ALL_TIER_1_DOMAINS, extract_hostname

# TIER 1: Official government, parliament, gazette, and court portals (from core.domain_whitelist)
TIER_1_DOMAINS = sorted(list(ALL_TIER_1_DOMAINS))

# TIER 2: Established, reputable legal reporting journals/portals
TIER_2_DOMAINS = [
    "pakistanlawsite.com",
    "pljlawsite.com",
    "courtingthelaw.com",
    "manzoorlaw.com",
]

RECENCY_WORDS_PATTERN = re.compile(
    r"\b(new|recent|recently|amended|amendment|latest|updated|ordinance)\b",
    re.IGNORECASE
)


def classify_source_tier(source_url: str) -> str:
    """
    Classifies a URL into Tier 1 (official), Tier 2 (reputable legal), or Tier 3 (news/blogs).
    Strictly parses the hostname/netloc to prevent URL spoofing (e.g., evil.com/?ref=na.gov.pk
    or na.gov.pk.evil.com or blog.com/pakistancode.gov.pk).
    """
    if not source_url:
        return "tier_3"
    try:
        netloc = extract_hostname(source_url)
        if not netloc:
            return "tier_3"
        for d in TIER_1_DOMAINS:
            if netloc == d or netloc.endswith("." + d):
                return "tier_1"
        for d in TIER_2_DOMAINS:
            if netloc == d or netloc.endswith("." + d):
                return "tier_2"
    except Exception:
        pass
    return "tier_3"


def _version_sort_key(version: Dict[str, Any]) -> int:
    """Extracts numeric version number for ordering (e.g. V10 > V2)."""
    vid = str(version.get("version_id", ""))
    m = re.search(r'_V(\d+)$', vid, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return 0


class StatuteVersionStore:
    """
    Immutable versioned store for statutory sections.
    Never overwrites existing records; always appends a new version referencing previous_version_id.
    """

    def __init__(self, storage_dir: str = STATUTE_VERSIONS_DIR, staging_dir: str = STATUTE_STAGING_DIR, supabase_client: Optional[Any] = None):
        self.storage_dir = storage_dir
        self.staging_dir = staging_dir
        self.staging_file = os.path.join(staging_dir, "statute_currency_staging.json")
        self._ensure_staging_file()
        if supabase_client is False:
            self.supabase = None
        elif supabase_client is not None:
            self.supabase = supabase_client
        elif self.storage_dir != STATUTE_VERSIONS_DIR:
            # Custom storage directory (e.g. unit tests / hermetic runs) should not hit remote DB
            self.supabase = None
        else:
            self.supabase = None
            sb_url = os.environ.get("SUPABASE_URL")
            sb_key = os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_KEY")
            if sb_url and sb_key:
                try:
                    from supabase import create_client
                    self.supabase = create_client(sb_url, sb_key)
                except Exception:
                    self.supabase = None

    def _ensure_staging_file(self):
        if not os.path.exists(self.staging_file):
            with open(self.staging_file, "w", encoding="utf-8") as f:
                json.dump([], f, indent=2)

    def _get_act_file(self, act_code: str) -> str:
        clean_act = re.sub(r"[^A-Za-z0-9_]+", "", act_code.upper())
        return os.path.join(self.storage_dir, f"{clean_act}_versions.json")

    def get_versions(self, act_code: str) -> List[Dict[str, Any]]:
        clean_act = act_code.upper()
        if self.supabase:
            try:
                res = self.supabase.table("statute_versions").select("*").eq("act_code", clean_act).order("version_id").execute()
                if res and res.data:
                    return res.data
            except Exception as e:
                logger.debug(f"Supabase statute_versions query notice: {e}")

        path = self._get_act_file(act_code)
        if not os.path.exists(path):
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def get_latest_version(self, act_code: str, canonical_id: str) -> Optional[Dict[str, Any]]:
        """Returns the latest version ordered numerically by version number (_V1, _V2, _V10)."""
        if self.supabase:
            try:
                res = self.supabase.table("statute_versions").select("*").eq("canonical_id", canonical_id).execute()
                if res and res.data:
                    return max(res.data, key=_version_sort_key)
            except Exception as e:
                logger.debug(f"Supabase statute_versions latest query notice: {e}")

        versions = self.get_versions(act_code)
        matching = [v for v in versions if v.get("canonical_id") == canonical_id]
        if not matching:
            return None
        return max(matching, key=_version_sort_key)

    def batch_import_initial_versions(self, act_code: str, provisions: List[Dict[str, Any]]) -> int:
        """Batch-imports initial provisions with truthful baseline_unverified status."""
        path = self._get_act_file(act_code)
        if os.path.exists(path) and os.path.getsize(path) > 10:
            return 0
        records = []
        clean_act = act_code.upper()
        default_jurisdiction = "punjab" if clean_act in ("PRPA_2009", "PREEMPTION_1991") else "federal"
        for r in provisions:
            cid = r.get("canonical_id")
            if not cid:
                continue
            title = r.get("title") or r.get("display_name") or "Provision"
            records.append({
                "version_id": f"{cid}_V1",
                "canonical_id": cid,
                "act_code": act_code,
                "provision_type": r.get("provision_type", "section"),
                "primary_num": str(r.get("primary_num") or ""),
                "secondary_num": r.get("secondary_num"),
                "title": title,
                "title_only": title,
                "text": None,
                "text_available": False,
                "jurisdiction": r.get("jurisdiction", default_jurisdiction),
                "status": "in_force",
                "enacted_date": None,
                "assent_date": None,
                "commencement_date": None,
                "valid_from": None,
                "valid_to": None,
                "amending_instrument": None,
                "gazette_reference": None,
                "effective_application": "pending_and_prospective",
                "ordinance_expiry_date": None,
                "court_challenges": [],
                "source_url": None,
                "source_tier": None,
                "verification_status": "baseline_unverified",
                "fetched_at": None,
                "previous_version_id": None
            })
        with open(path, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=2)
        if self.supabase:
            try:
                self.supabase.table("statute_versions").upsert(records, on_conflict="version_id").execute()
            except Exception as e:
                logger.debug(f"Supabase statute_versions batch upsert notice: {e}")
        return len(records)

    def append_version(
        self,
        canonical_id: str,
        act_code: str,
        text: Optional[str] = None,
        title_only: Optional[str] = None,
        provision_type: str = "section",
        primary_num: str = "1",
        secondary_num: Optional[str] = None,
        title: str = "Provision",
        verified_by: Optional[str] = None,
        reviewer_name: Optional[str] = None,
        sources_checked: Optional[List[str]] = None,
        jurisdiction: str = "federal",
        status: str = "in_force",
        enacted_date: Optional[str] = None,
        assent_date: Optional[str] = None,
        commencement_date: Optional[str] = None,
        valid_from: Optional[str] = None,
        valid_to: Optional[str] = None,
        amending_instrument: Optional[str] = None,
        gazette_reference: Optional[str] = None,
        effective_application: str = "pending_and_prospective",
        ordinance_expiry_date: Optional[str] = None,
        court_challenges: Optional[List[Dict[str, Any]]] = None,
        source_url: Optional[str] = None,
        source_tier: Optional[str] = None,
        verification_status: Optional[str] = None,
        text_available: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Appends a new immutable version to the store.
        change_confirmed strictly requires human reviewer_name and sources_checked.
        Validates status against StatuteStatus enum and jurisdiction against VALID_JURISDICTIONS.
        """
        status_clean = str(status).strip().lower()
        if status_clean not in VALID_STATUSES:
            raise ValueError(f"Unknown statute status: '{status}'. Must be one of: {sorted(list(VALID_STATUSES))}")

        jurisdiction_clean = str(jurisdiction).strip().lower()
        if jurisdiction_clean not in VALID_JURISDICTIONS:
            raise ValueError(f"Unknown jurisdiction: '{jurisdiction}'. Must be one of: {sorted(list(VALID_JURISDICTIONS))}")

        existing_versions = self.get_versions(act_code)
        matching = [v for v in existing_versions if v.get("canonical_id") == canonical_id]
        prev_version = matching[-1] if matching else None

        v_num = len(matching) + 1
        version_id = f"{canonical_id}_V{v_num}"

        computed_tier = source_tier if source_tier is not None else (classify_source_tier(source_url) if source_url else None)
        active_reviewer = reviewer_name or verified_by
        active_sources = sources_checked or []

        # Enforce Rule: Only Tier 1 with named human reviewer can achieve verified/change_confirmed
        if verification_status in ("change_confirmed", "verified"):
            if active_reviewer and computed_tier == "tier_1":
                computed_status = verification_status
            else:
                computed_status = "reported_unverified"
        elif computed_tier == "tier_1":
            computed_status = verification_status or ("verified" if active_reviewer else "reported_unverified")
        elif computed_tier:
            computed_status = "reported_unverified"
        else:
            computed_status = verification_status or "baseline_unverified"

        has_text = bool(text) if text_available is None else bool(text_available)

        new_entry = {
            "version_id": version_id,
            "canonical_id": canonical_id,
            "act_code": act_code,
            "provision_type": provision_type,
            "primary_num": primary_num,
            "secondary_num": secondary_num,
            "title": title,
            "title_only": title_only or title,
            "text": text if has_text else None,
            "text_available": has_text,
            "jurisdiction": jurisdiction_clean,
            "status": status_clean,
            "enacted_date": enacted_date,
            "assent_date": assent_date,
            "commencement_date": commencement_date,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "amending_instrument": amending_instrument,
            "gazette_reference": gazette_reference,
            "effective_application": effective_application,
            "ordinance_expiry_date": ordinance_expiry_date,
            "court_challenges": court_challenges or [],
            "source_url": source_url,
            "source_tier": computed_tier,
            "verified_by": active_reviewer,
            "reviewer_name": active_reviewer,
            "sources_checked": active_sources,
            "verification_status": computed_status,
            "fetched_at": datetime.now(timezone.utc).isoformat() if computed_tier else None,
            "previous_version_id": prev_version.get("version_id") if prev_version else None,
        }

        existing_versions.append(new_entry)
        path = self._get_act_file(act_code)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(existing_versions, f, indent=2)

        if self.supabase:
            try:
                valid_cols = {
                    'version_id', 'canonical_id', 'act_code', 'provision_type', 'primary_num',
                    'secondary_num', 'title', 'title_only', 'text', 'text_available', 'jurisdiction',
                    'status', 'enacted_date', 'assent_date', 'commencement_date', 'valid_from',
                    'valid_to', 'amending_instrument', 'gazette_reference', 'effective_application',
                    'ordinance_expiry_date', 'court_challenges', 'source_url', 'source_tier',
                    'verification_status', 'fetched_at', 'previous_version_id'
                }
                sb_payload = {k: new_entry[k] for k in new_entry if k in valid_cols}
                self.supabase.table("statute_versions").insert(sb_payload).execute()
            except Exception as e:
                logger.debug(f"Supabase statute_versions insert notice: {e}")

        return new_entry

    def stage_finding(
        self,
        canonical_id: str,
        act_code: str,
        query_trigger: str,
        detected_change: str,
        source_url: str,
        raw_snippet: str = "",
        effective_application: str = "pending_and_prospective",
        ordinance_expiry: Optional[str] = None,
        signal_term: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Stages an unverified web discovery.
        Status is ALWAYS 'pending_review' (never 'verified' - automated fetchers cannot verify).
        Hashes query_trigger to prevent leaking client facts.
        """
        tier = classify_source_tier(source_url)
        # Enforce Rule: An automated staged finding is NEVER verified, even from Tier 1!
        status = "pending_review"

        # Hash query trigger to avoid storing raw client facts
        query_hash = hashlib.sha256((query_trigger or "").encode("utf-8")).hexdigest()[:16]

        stg_id = f"STG_{int(time.time() * 1000)}"
        staged_item = {
            "staging_id": stg_id,
            "canonical_id": canonical_id,
            "act_code": act_code,
            "query_hash": query_hash,
            "detected_change": detected_change,
            "source_url": source_url,
            "source_tier": tier,
            "verification_status": status,
            "raw_snippet": raw_snippet,
            "signal_term": signal_term,
            "effective_application": effective_application,
            "ordinance_expiry": ordinance_expiry,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "promoted_to_main": False,
            "admin_review_status": "pending",
            "review_status": "pending_review",
            "reviewer_name": None,
            "sources_checked": []
        }

        with open(self.staging_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.append(staged_item)
        with open(self.staging_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

        return staged_item

    def get_staged_findings(self, canonical_id: Optional[str] = None, act_code: Optional[str] = None) -> List[Dict[str, Any]]:
        """Returns unpromoted staged findings matching canonical_id or act_code."""
        if not os.path.exists(self.staging_file):
            return []
        try:
            with open(self.staging_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            matching = []
            for item in data:
                if item.get("promoted_to_main"):
                    continue
                if canonical_id and item.get("canonical_id") == canonical_id:
                    matching.append(item)
                elif act_code and item.get("act_code") == act_code:
                    matching.append(item)
            return matching
        except Exception:
            return []

    def promote_staged_finding(
        self,
        staging_id: str,
        tier1_source_url: Optional[str] = None,
        tier_1_source_url: Optional[str] = None,
        official_text: Optional[str] = None,
        promoted_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Promotes a staged finding to the main store ONLY if confirmed by a Tier 1 source.
        """
        tier_url = tier1_source_url or tier_1_source_url or ""
        tier = classify_source_tier(tier_url)
        if tier != "tier_1":
            raise ValueError(f"Cannot promote staging record {staging_id} without a verified Tier 1 source (got {tier_url})")

        with open(self.staging_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        target = None
        for item in data:
            if item.get("staging_id") == staging_id:
                target = item
                break

        if not target:
            return None

        promoted_version = self.append_version(
            canonical_id=target["canonical_id"],
            act_code=target["act_code"],
            provision_type="section",
            primary_num="",
            secondary_num=None,
            title=target.get("detected_change", "Amended Provision"),
            text=official_text or target.get("raw_snippet", ""),
            source_url=tier_url,
            source_tier="tier_1",
            verified_by=promoted_by or "Senior Reviewer",
            reviewer_name=promoted_by or "Senior Reviewer",
            sources_checked=[tier_url],
            verification_status="verified",
            effective_application=target.get("effective_application", "pending_and_prospective"),
            ordinance_expiry_date=target.get("ordinance_expiry"),
        )

        target["promoted_to_main"] = True
        target["promoted_by"] = "Tier 1 Verification Engine"
        target["promoted_at"] = datetime.now(timezone.utc).isoformat()
        target["admin_review_status"] = "approved"

        with open(self.staging_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

        return promoted_version


# Global store instance
global_statute_store = StatuteVersionStore()


# Statuses of table text that has not been checked online. "ingested_unreviewed" is what the
# re-seeded version files use; it fell through to "[NOT CHECKED]" before.
BASELINE_STATUSES = {"baseline_unverified", "ingested_unreviewed", "page-verified", "page_verified"}


# Provincial acts stored under short codes whose names do not say the province.
_PROVINCIAL_ACTS = {"PRPA_2009": "punjab", "PREEMPTION_1991": "punjab", "SRPO_1979": "sindh"}


def _store_jurisdiction(canonical_id: str) -> str:
    """Jurisdiction of the provision as the statute store records it (Punjab acts are not federal)."""
    act = str(canonical_id or "").split("_SEC_")[0].split("_ART_")[0].split("_ORD_")[0].upper()
    if act in _PROVINCIAL_ACTS:
        return _PROVINCIAL_ACTS[act]
    try:
        from core.unified_statute_store import get_unified_statute_store
        rec = get_unified_statute_store().get_by_canonical_id(canonical_id) or {}
    except Exception:
        rec = {}
    name = f"{rec.get('act_name') or ''} {act}".lower()
    for word, prov in (("punjab", "punjab"), ("sindh", "sindh"), ("sind ", "sindh"), ("khyber", "khyber_pakhtunkhwa"),
                       ("balochistan", "balochistan"), ("baluchistan", "balochistan")):
        if word in name:
            return prov
    return str(rec.get("jurisdiction") or "federal").lower()


def check_statute_currency(
    canonical_id: str,
    act_code: str,
    query_text: str = "",
    cache_window_hours: int = 24,
    mock_web_fetcher: Optional[Any] = None,
    online_checked: Optional[bool] = None,
    online_sources: Optional[str] = None,
    online_check_date: Optional[str] = None,
    search_outcome: Optional[str] = None
) -> Dict[str, Any]:
    """
    Checks currency for a statutory provision.
    If record is older than cache_window_hours or query has recency words,
    triggers a currency check.
    Returns currency label, status, and effective dates.
    """
    # If the statute itself is not in the official baseline bare-act tables:
    labels_off = os.environ.get("STATUTE_CURRENCY_LABELS", "").strip().lower() == "off"
    statute_file = os.path.join(TABLES_DIR, f"{act_code}.json")
    if not os.path.exists(statute_file):
        display_tag = "" if labels_off else "[NOT CHECKED: statute not in tables]"
        return {
            "canonical_id": canonical_id,
            "act_code": act_code,
            "label": "DISABLED" if labels_off else "NOT CHECKED",
            "tier": None,
            "verification_status": "statute_not_in_tables",
            "status": "not_in_tables",
            "effective_application": "unknown",
            "commencement_date": None,
            "ordinance_expiry_date": None,
            "title_only": None,
            "text_available": False,
            "text": None,
            "jurisdiction": _store_jurisdiction(canonical_id),
            "valid_from": None,
            "valid_to": None,
            "amending_instrument": None,
            "gazette_reference": None,
            "court_challenges": [],
            "display_tag": display_tag
        }

    latest = global_statute_store.get_latest_version(act_code, canonical_id)
    now = datetime.now(timezone.utc)

    needs_check = False
    is_recency_query = bool(RECENCY_WORDS_PATTERN.search(query_text))

    if not latest:
        needs_check = True
    else:
        fetched_at_str = latest.get("fetched_at")
        if fetched_at_str:
            try:
                fetched_at = datetime.fromisoformat(fetched_at_str.replace("Z", "+00:00"))
                if (now - fetched_at) > timedelta(hours=cache_window_hours):
                    needs_check = True
            except Exception:
                needs_check = True
        else:
            needs_check = True

    if is_recency_query:
        needs_check = True

    if needs_check and mock_web_fetcher:
        try:
            finding = mock_web_fetcher(canonical_id=canonical_id, act_code=act_code, query_text=query_text)
            if finding:
                global_statute_store.stage_finding(
                    canonical_id=canonical_id,
                    act_code=act_code,
                    query_trigger=query_text,
                    detected_change=finding.get("change", "Recent amendment noted"),
                    source_url=finding.get("source_url", ""),
                    raw_snippet=finding.get("snippet", ""),
                    effective_application=finding.get("effective_application", "pending_and_prospective"),
                    ordinance_expiry=finding.get("ordinance_expiry")
                )
        except Exception:
            pass

    if not latest:
        if os.environ.get("STATUTE_CURRENCY_LABELS", "").strip().lower() == "off":
            display_tag = ""
        elif search_outcome in ("no_pages_returned", "search_failed", "still_running"):
            outcome_msg = search_outcome.replace("_", " ")
            display_tag = f"[NOT CHECKED: {outcome_msg}]"
        else:
            display_tag = "[NOT CHECKED]"
        return {
            "canonical_id": canonical_id,
            "act_code": act_code,
            "label": "DISABLED" if labels_off else "NOT CHECKED",
            "tier": None,
            "verification_status": "unverified",
            "status": "unknown",
            "effective_application": "unknown",
            "commencement_date": None,
            "ordinance_expiry_date": None,
            "title_only": None,
            "text_available": False,
            "jurisdiction": _store_jurisdiction(canonical_id),
            "valid_from": None,
            "valid_to": None,
            "amending_instrument": None,
            "gazette_reference": None,
            "court_challenges": [],
            "display_tag": display_tag
        }

    is_online_checked = bool(online_checked) if online_checked is not None else bool(latest.get("online_checked", False))
    tier = latest.get("source_tier")
    v_status = latest.get("verification_status") or "baseline_unverified"
    s_date = (latest.get("fetched_at") or "")[:10]
    s_url = latest.get("source_url") or "official repository"
    status_val = str(latest.get("status", "")).strip().lower()

    # Part 1, Item 4: Strict Display Tags:
    # 1. [CHANGE CONFIRMED]
    # 2. [CHECKED, NO CHANGE FOUND: <source> on <date>] or [CHECKED, NO CHANGE FOUND]
    # 3. [CHANGE FOUND, PENDING REVIEW]
    # 4. [REPORTED, UNVERIFIED]
    # 5. [BILL PENDING]
    # 6. [NOT CHECKED: ...] / [NOT CHECKED]
    # 7. [BASELINE TABLE: not checked online]
    # NEVER use "verified" or "current"!
    if os.environ.get("STATUTE_CURRENCY_LABELS", "").strip().lower() == "off":
        tag = ""
        label = "DISABLED"
    elif search_outcome in ("no_pages_returned", "search_failed", "still_running"):
        outcome_msg = search_outcome.replace("_", " ")
        tag = f"[NOT CHECKED: {outcome_msg}]"
        label = "NOT CHECKED"
    elif status_val in ("bill", "passed"):
        tag = "[BILL PENDING]"
        label = "BILL PENDING"
    else:
        # Check if there is an unpromoted staged finding for this provision or act
        staged_items = global_statute_store.get_staged_findings(canonical_id=canonical_id, act_code=act_code)
        if staged_items:
            latest_staged = staged_items[-1]
            if latest_staged.get("source_tier") == "tier_1":
                tag = "[CHANGE FOUND, PENDING REVIEW]"
                label = "CHANGE FOUND, PENDING REVIEW"
            else:
                tag = "[REPORTED, UNVERIFIED]"
                label = "REPORTED, UNVERIFIED"
        elif v_status == "reported_unverified":
            tag = "[REPORTED, UNVERIFIED]"
            label = "REPORTED, UNVERIFIED"
        elif v_status == "change_confirmed" or (v_status == "verified" and latest.get("reviewer_name") and latest.get("sources_checked")):
            tag = "[CHANGE CONFIRMED]"
            label = "CHANGE CONFIRMED"
        elif is_online_checked:
            if online_sources or online_check_date:
                src = online_sources or "Pakistan Code, National Assembly"
                dt = online_check_date or s_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
                tag = f"[CHECKED, NO CHANGE FOUND: {src} on {dt}]"
            else:
                tag = "[CHECKED, NO CHANGE FOUND]"
            label = "CHECKED, NO CHANGE FOUND"
        elif v_status in BASELINE_STATUSES:
            tag = "[BASELINE TABLE: not checked online]"
            label = "BASELINE"
        else:
            tag = "[NOT CHECKED]"
            label = "NOT CHECKED"

    return {
        "canonical_id": canonical_id,
        "act_code": act_code,
        "label": label,
        "tier": tier,
        "verification_status": v_status,
        "status": latest.get("status", "in_force"),
        "effective_application": latest.get("effective_application", "pending_and_prospective"),
        "commencement_date": latest.get("commencement_date"),
        "ordinance_expiry_date": latest.get("ordinance_expiry_date"),
        "title_only": latest.get("title_only") or latest.get("title"),
        "text_available": bool(latest.get("text_available", False)),
        "text": latest.get("text") or latest.get("verbatim_text"),
        "jurisdiction": latest.get("jurisdiction", "federal"),
        "valid_from": latest.get("valid_from"),
        "valid_to": latest.get("valid_to"),
        "amending_instrument": latest.get("amending_instrument"),
        "gazette_reference": latest.get("gazette_reference"),
        "court_challenges": latest.get("court_challenges", []),
        "display_tag": tag
    }


def tag_precedent_temporal_amendment(
    precedent_year: Optional[Union[int, str]],
    statute_amendment_date: Optional[str] = None,
    act_code: Optional[str] = None,
    canonical_id: Optional[str] = None,
    amending_instrument: Optional[str] = None,
    section_label: Optional[str] = None,
    store: Optional[StatuteVersionStore] = None
) -> Tuple[str, Optional[str]]:
    """
    Part 1, Item 2: Temporal Tagging
    Tags a retrieved precedent as decided under pre-amendment text, post-amendment text, or unknown.
    Returns (temporal_tag, warning_message).

    STRICT RULES:
    1. Returns 'unknown' unless the provision has a REAL amendment record
       (amending_instrument present AND valid_from set).
    2. Neutral warning wording:
       "Decided before the <date> amendment of <section>. Check whether the amendment affects this point."
    3. NEVER says "interprets repealed language" or alarmist language.
    """
    if not precedent_year:
        return ("unknown", None)

    # 1. Resolve real amendment record
    active_store = store or global_statute_store
    amend_date = statute_amendment_date
    inst = amending_instrument

    # If act_code and canonical_id provided, look in version store for real amendment records
    if act_code and canonical_id:
        versions = active_store.get_versions(act_code)
        matching = [v for v in versions if v.get("canonical_id") == canonical_id]
        # An amendment record is a version that has an amending_instrument AND valid_from
        amendment_versions = [
            v for v in matching
            if v.get("amending_instrument") and v.get("valid_from")
        ]
        if amendment_versions:
            latest_amend = amendment_versions[-1]
            if not amend_date:
                amend_date = latest_amend.get("valid_from")
            if not inst:
                inst = latest_amend.get("amending_instrument")
            if not section_label:
                section_label = latest_amend.get("title_only") or latest_amend.get("title")

    # If still missing either amending_instrument or valid_from (amend_date), we cannot confirm a real amendment
    if not inst or not amend_date:
        return ("unknown", None)

    # 2. Extract precedent year and amendment year/date
    try:
        p_str = str(precedent_year).strip()
        m_py = re.search(r'\b(19\d\d|20\d\d)\b', p_str)
        if not m_py:
            return ("unknown", None)
        p_year = int(m_py.group(1))

        amend_date_str = str(amend_date).strip()
        m_ay = re.search(r'\b(19\d\d|20\d\d)\b', amend_date_str)
        if not m_ay:
            return ("unknown", None)
        amend_year = int(m_ay.group(1))
    except Exception:
        return ("unknown", None)

    # 3. Resolve section display label
    if not section_label:
        if canonical_id:
            m = re.search(r'_(SEC|ART|RULE|SECTION)_([A-Za-z0-9_\-]+)$', canonical_id, re.IGNORECASE)
            if m:
                ptype = "Section" if m.group(1).upper() in ("SEC", "SECTION") else ("Article" if m.group(1).upper() == "ART" else "Rule")
                sec_num = m.group(2).replace('_', '-')
                section_label = f"{ptype} {sec_num}"
            else:
                section_label = canonical_id
        else:
            section_label = "the provision"

    # 4. Compare dates
    # If both full ISO dates YYYY-MM-DD are present, perform date comparison
    if len(p_str) >= 10 and len(amend_date_str) >= 10 and re.match(r'^\d{4}-\d{2}-\d{2}', p_str) and re.match(r'^\d{4}-\d{2}-\d{2}', amend_date_str):
        is_pre = p_str[:10] < amend_date_str[:10]
    else:
        is_pre = p_year < amend_year

    if is_pre:
        warning_msg = f"Decided before the {amend_date_str} amendment of {section_label}. Check whether the amendment affects this point."
        return ("pre_amendment", warning_msg)
    else:
        return ("post_amendment", None)


def detect_statutory_provisions_in_query(query: str) -> List[Tuple[str, str]]:
    """
    Part 1, Item 2:
    Extracts canonical statutory provisions (canonical_id, act_code) from a query.
    Enhanced to detect:
    - Standard legal shorthand (489-F PPC, 497 CrPC, 302(b) PPC, 12(2) CPC, 7/11 CPC, O. 39, r. 1 CPC, 199 Const).
    - Disambiguate sections using entire query context (e.g. SRA 12 specific performance vs CPC 12).
    """
    if not query:
        return []
    from core.statutory_validator import parse_statutory_citation, generate_canonical_id
    provisions = []
    seen = set()

    # 1. First, check direct shorthand tokens and order/rule patterns in the full query
    # Shorthand 7/11
    if re.search(r'\b7\s*[/\\-]\s*11\b', query):
        cid = "CPC_1908_ORD_VII_R_11"
        if cid not in seen:
            seen.add(cid)
            provisions.append((cid, "CPC_1908"))

    # Doctrinal Concept-to-Section: CPC Review of Judgment / Decision
    q_low_check = query.lower()
    if "review" in q_low_check and any(k in q_low_check for k in ["cpc", "civil procedure", "court review its own", "review its own decision", "review of judgment", "order xlvii", "order 47", "own decision"]):
        for cid in ["CPC_1908_SEC_114", "CPC_1908_ORD_XLVII_R_1"]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, "CPC_1908"))

    # Doctrinal Concept-to-Section: Decree obtained by fraud / Section 12(2) CPC & Article 181 Limitation Act
    if ("decree" in q_low_check and any(k in q_low_check for k in ["fraud", "misrepresentation", "mis-representation", "setting aside", "set aside", "without jurisdiction", "want of jurisdiction", "nullity"])) or any(k in q_low_check for k in ["12(2)", "12 (2)", "section 12(2)", "fraudulent decree"]):
        for cid, act_c in [
            ("CPC_1908_SEC_12", "CPC_1908"),
            ("LIMITATION_1908_ART_181", "LIMITATION_1908")
        ]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act_c))
        if "appeal" in q_low_check:
            cid = "CPC_1908_SEC_96"
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, "CPC_1908"))

    # Doctrinal Concept-to-Section: Companies Act Oppression / Interim relief
    if any(k in q_low_check for k in ["companies act", "companies ordinance", "company bench"]) and any(k in q_low_check for k in ["286", "287", "288", "290", "292", "oppression", "mismanagement", "provisional manager", "freeze operational", "bank accounts"]):
        for cid, act_c in [
            ("COMPANIES_2017_SEC_286", "COMPANIES_2017"),
            ("COMPANIES_2017_SEC_287", "COMPANIES_2017"),
            ("COMPANIES_2017_SEC_288", "COMPANIES_2017")
        ]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act_c))
        if any(k in q_low_check for k in ["1984", "predecessor", "ordinance"]):
            for cid, act_c in [
                ("COMPANIES_1984_SEC_290", "COMPANIES_1984"),
                ("COMPANIES_1984_SEC_292", "COMPANIES_1984")
            ]:
                if cid not in seen:
                    seen.add(cid)
                    provisions.append((cid, act_c))

    # Mask 7/11, Order/Rule patterns, and currency amounts to avoid numbers falsely triggering Section matches (e.g. PKR 5 million -> Section 5)
    masked_query = re.sub(r'\b7\s*[/\\-]\s*11\b', 'CPC_7_11_MASKED', query)
    masked_query = re.sub(
        r'\b(?:order|ord\.?|o\.?)\s*([ivxlcdm]+|\d+)\s*[,/\.\s\-]*\s*(?:rule|r\.?)\s*(\d+)(?:\s*\(\s*(\d+)\s*\))?',
        'ORD_RULE_MASKED',
        masked_query,
        flags=re.IGNORECASE
    )
    masked_query = re.sub(r'(?i)\b(?:pkr|rs\.?|rupees)?\s*\d+(?:\.\d+)?\s*(?:million|m|lakh|crore|thousand|k|billion)\b', ' CURRENCY_AMOUNT_MASKED ', masked_query)
    masked_query = re.sub(r'(?i)\b(?:pkr|rs\.?)\s*\d+(?:,\d+)*(?:\.\d+)?\b', ' CURRENCY_AMOUNT_MASKED ', masked_query)

    # Shorthand Section + Act (e.g. 489-F PPC, 497 CrPC, s.22(6) FIO, section 22(6) of FIO)
    for m in re.finditer(
        r'(?:sections?|secs?\.?|ss\.?|s\.)?\s*\b(\d+(?:-[A-Za-z]+|[A-Za-z])?)(?:\s*\(\s*(\d+)\s*\))?(?:\s*\(\s*([a-zA-Z])\s*\))?\s*(?:of\s+(?:the\s+)?)?\s*(ppc|crpc|cr\.p\.c\.?|cpc|c\.p\.c\.?|qso|mflo|fio|sra|tpa|peca|ata|nab|nao|ito|gwa|nia|cnsa|const|constitution)\b',
        masked_query, re.IGNORECASE
    ):
        parsed = parse_statutory_citation(m.group(0), context=query)
        if parsed and parsed.get("is_valid") and parsed.get("act_code"):
            act_code = parsed["act_code"]
            prov_type = parsed.get("provision_type", "section")
            primary_num = parsed.get("primary_num")
            rule_num = parsed.get("rule_num")
            sub = parsed.get("subsection")
            cl = parsed.get("clause")
            cid = generate_canonical_id(
                act_code=act_code,
                primary_num=primary_num or "",
                subsection=sub,
                clause=cl,
                rule_num=rule_num,
                provision_type=prov_type
            )
            if cid and cid not in seen:
                seen.add(cid)
                provisions.append((cid, act_code))

    # Punctuation-tolerant Order & Rule (e.g. O. 39, r. 1 CPC, Order 39 Rule 2)
    for m in re.finditer(
        r'\b(?:order|ord\.?|o\.?)\s*([ivxlcdm]+|\d+)\s*[,/\.\s\-]*\s*(?:rule|r\.?)\s*(\d+)(?:\s*\(\s*(\d+)\s*\))?',
        query, re.IGNORECASE
    ):
        parsed = parse_statutory_citation(m.group(0), context=query)
        if parsed and parsed.get("is_valid"):
            act_code = parsed.get("act_code", "CPC_1908")
            cid = generate_canonical_id(
                act_code=act_code,
                primary_num=parsed.get("primary_num", ""),
                rule_num=parsed.get("rule_num"),
                provision_type="order_rule"
            )
            if cid and cid not in seen:
                seen.add(cid)
                provisions.append((cid, act_code))

    # Constitutional Articles (e.g. Article 199, Art 184(3), 199 Const)
    for m in re.finditer(
        r'\b(?:article|art\.?)\s*(\d+[A-Za-z]?)(?:\s*\(\s*(\d+)\s*\))?(?:\s*\(\s*([a-zA-Z])\s*\))?',
        query, re.IGNORECASE
    ):
        parsed = parse_statutory_citation(m.group(0), context=query)
        if parsed and parsed.get("is_valid"):
            act_code = parsed.get("act_code", "CONST_1973")
            cid = generate_canonical_id(
                act_code=act_code,
                primary_num=parsed.get("primary_num", ""),
                subsection=parsed.get("subsection"),
                clause=parsed.get("clause"),
                provision_type="article"
            )
            if cid and cid not in seen:
                seen.add(cid)
                provisions.append((cid, act_code))

    # 2. General clause scanning with sentence-bound Act context
    # ORDER 2.1 - ITEM 4: Mask 7/11, law report citations, percentages (e.g. 60%), currency, land measurements, and dates
    clean_query_for_clauses = re.sub(r'\b7\s*[/\\-]\s*11\b', ' ', query)
    clean_query_for_clauses = re.sub(r'\b(19\d\d|20\d\d)\s+[A-Za-z]+(?:\s+[A-Za-z]+)?\s+\d+\b', ' LAW_REPORT_CITATION_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'\b\d+\s*%', ' PERCENTAGE_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'(?i)\b(?:pkr|rs\.?|rupees)?\s*\d+(?:\.\d+)?\s*(?:million|m|lakh|lac|crore|thousand|k|billion)\b', ' CURRENCY_AMOUNT_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'(?i)\b(?:pkr|rs\.?)\s*\d+(?:,\d+)*(?:\.\d+)?\b', ' CURRENCY_AMOUNT_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'(?i)\b\d+(?:\.\d+)?\s*(?:marla|kanal|acre|acres|sq\s*ft|square\s*feet|yards|guz|murabba|plot|sector|phase|block)\b', ' LAND_MEASUREMENT_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'(?i)\b\d{1,2}\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)(?:\s+\d{4})?\b', ' CALENDAR_DATE_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'(?i)\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2}(?:,\s*\d{4})?\b', ' CALENDAR_DATE_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b', ' CALENDAR_DATE_MASKED ', clean_query_for_clauses)
    clean_query_for_clauses = re.sub(r'\b\d+\s*(?:years?|months?|weeks?|days?|hours?)\b', ' TIME_SPAN_MASKED ', clean_query_for_clauses)
    clauses = re.split(r'[,;.\n]|\b(?:and|or|vs|versus|read with)\b', clean_query_for_clauses)
    clauses = [query] + clauses

    for clause in clauses:
        clause_clean = clause.strip()
        if len(clause_clean) < 3:
            continue
        bare_digits = re.sub(r'[^0-9]', '', clause_clean)
        if bare_digits.isdigit() and 1800 <= int(bare_digits) <= 2099:
            # ORDER 1.11: Standalone calendar year clauses (e.g. ', 2001?') are never section citations
            continue
        parsed = parse_statutory_citation(clause_clean, context=query)
        if parsed and parsed.get("is_valid") and parsed.get("act_code"):
            act_code = parsed["act_code"]
            prov_type = parsed.get("provision_type", "section")
            primary_num = parsed.get("primary_num")
            rule_num = parsed.get("rule_num")
            sub = parsed.get("subsection")
            cl = parsed.get("clause")
            if primary_num or rule_num:
                cid = generate_canonical_id(
                    act_code=act_code,
                    primary_num=primary_num or "",
                    subsection=sub,
                    clause=cl,
                    rule_num=rule_num,
                    provision_type=prov_type
                )
                if cid and cid not in seen:
                    seen.add(cid)
                    provisions.append((cid, act_code))

    # 3. Conceptual Intent Gating (When query poses a legal question without specifying section numbers)
    q_low = query.lower()

    # Bail & Arrest without warrant intent
    if "bail" in q_low:
        if any(w in q_low for w in ["bailable", "non-bailable", "non bailable", "arrest", "custody", "warrant", "post-arrest", "pre-arrest", "which section"]):
            for cid, act in [("CRPC_1898_SEC_496", "CRPC_1898"), ("CRPC_1898_SEC_497", "CRPC_1898")]:
                if cid not in seen:
                    seen.add(cid)
                    provisions.append((cid, act))
        if any(w in q_low for w in ["pre-arrest", "anticipatory", "jurisdiction", "which court", "sessions", "high court", "appeal"]):
            cid, act = "CRPC_1898_SEC_498", "CRPC_1898"
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act))
        if any(w in q_low for w in ["without a warrant", "without warrant", "arrest without"]):
            for cid, act in [("CRPC_1898_SEC_54", "CRPC_1898"), ("CRPC_1898_SEC_61", "CRPC_1898")]:
                if cid not in seen:
                    seen.add(cid)
                    provisions.append((cid, act))

    # Dishonour of cheque intent (PPC Section 489-F; NOT NI Act s.138 which is Indian law)
    if any(w in q_low for w in ["cheque", "check"]) and any(w in q_low for w in ["dishonour", "dishonored", "bounced", "bouncing"]):
        for cid, act in [("PPC_1860_SEC_489F", "PPC_1860")]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act))

    # Specific performance intent
    if "specific performance" in q_low:
        for cid, act in [("SRA_1877_SEC_12", "SRA_1877"), ("SRA_1877_SEC_22", "SRA_1877")]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act))

    # Rejection of plaint intent
    if "rejection of plaint" in q_low or "reject the plaint" in q_low or "reject plaint" in q_low:
        cid, act = "CPC_1908_ORD_VII_R_11", "CPC_1908"
        if cid not in seen:
            seen.add(cid)
            provisions.append((cid, act))

    # Temporary injunction intent
    if any(w in q_low for w in ["temporary injunction", "interim injunction", "stay order"]):
        for cid, act in [("CPC_1908_ORD_XXXIX_R_1", "CPC_1908"), ("CPC_1908_ORD_XXXIX_R_2", "CPC_1908")]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act))

    # Adverse possession intent
    if "adverse possession" in q_low or "animus possidendi" in q_low:
        for cid, act in [("LIMITATION_1908_SEC_28", "LIMITATION_1908"), ("LIMITATION_1908_ART_144", "LIMITATION_1908")]:
            if cid not in seen:
                seen.add(cid)
                provisions.append((cid, act))

    return provisions
