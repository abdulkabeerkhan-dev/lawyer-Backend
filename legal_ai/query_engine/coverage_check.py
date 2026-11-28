"""Coverage check: before the answer is written, a fast model names the statutory provisions a
careful advocate would also need (limitation article, evidence rule, registration or stamp rule,
procedure) that are not in the evidence pack yet. Each one is resolved against the statute store
and, if we hold it, added to the pack. Without this, answers said "no Limitation Act article is
in the sources" for questions where we hold the article (e.g. Art. 113 for specific performance)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger(__name__)

MAX_EXTRA = 6

# Common names and abbreviations of the acts advocates cite most, mapped to store act codes.
ACT_ALIASES: Dict[str, str] = {
    "transfer of property act": "TPA_1882", "tpa": "TPA_1882",
    "specific relief act": "SRA_1877", "sra": "SRA_1877",
    "limitation act": "LIMITATION_1908",
    "registration act": "REGISTRATION_1908",
    "stamp act": "STAMP_1899",
    "qanun e shahadat order": "QSO_1984", "qanun e shahadat": "QSO_1984", "qso": "QSO_1984",
    "contract act": "CONTRACT_1872",
    "code of civil procedure": "CPC_1908", "cpc": "CPC_1908", "civil procedure code": "CPC_1908",
    "code of criminal procedure": "CRPC_1898", "crpc": "CRPC_1898", "criminal procedure code": "CRPC_1898",
    "pakistan penal code": "PPC_1860", "ppc": "PPC_1860",
    "constitution": "CONST_1973", "constitution of pakistan": "CONST_1973",
    "constitution of the islamic republic of pakistan": "CONST_1973",
    "negotiable instruments act": "NIA_1881",
    "punjab rented premises act": "PRPA_2009",
    "family courts act": "FAMILY_COURTS_1964",
    "muslim family laws ordinance": "MFLO_1961",
    "dissolution of muslim marriages act": "DMMA_1939",
    "guardians and wards act": "GWA_1890",
    "financial institutions recovery of finances ordinance": "FIO_2001",
    "court fees act": "COURT_FEES_1870",
    "succession act": "SUCCESSION_1925",
    "partnership act": "PARTNERSHIP_1932",
    "sale of goods act": "SALE_OF_GOODS_1930",
    "general clauses act": "GENERAL_CLAUSES_1897",
    "control of narcotic substances act": "CNSA_1997",
    "anti terrorism act": "ATA_1997",
    "national accountability ordinance": "NAO_1999",
    "punjab pre emption act": "PREEMPTION_1991",
    "arbitration act": "ARBITRATION_1940",
    "benami transactions prohibition act": "BENAMI_2017",
    "easements act": "EASEMENTS_1882",
    "land acquisition act": "LAND_ACQUISITION_1894",
    "trusts act": "TRUST_1882",
    "legal practitioners and bar councils act": "LEGAL_PRACTITIONERS_BAR_COUNCILS_1973",
}

UNIT_CODES = {"section": "SEC", "article": "ART", "order": "ORD", "rule": "R"}


def _norm(name: str) -> str:
    n = re.sub(r"\([^)]*\)", " ", name or "")
    n = re.sub(r"[^a-z0-9 ]+", " ", n.lower().replace("-", " "))
    return re.sub(r"\s+", " ", n).strip()


def _strip_year(n: str) -> str:
    return re.sub(r"\b(1[89]\d\d|20\d\d)\b", "", n).strip()


class ActIndex:
    """Act name -> act code, built from the statute store's act names plus ACT_ALIASES."""

    def __init__(self, act_names: Dict[str, str]):
        self.codes = set(act_names)
        self.by_name: Dict[str, str] = {}
        for code, name in act_names.items():
            n = _norm(name)
            if n:
                self.by_name.setdefault(n, code)
                self.by_name.setdefault(_strip_year(n), code)

    def resolve(self, act: str) -> Optional[str]:
        n = _norm(act)
        if not n:
            return None
        bare = _strip_year(n)
        for key in (bare, re.sub(r"^the ", "", bare), re.sub(r"\b(?:west )?pakistan\b|\bpunjab\b", "", bare).strip()):
            if key in ACT_ALIASES and ACT_ALIASES[key] in self.codes:
                return ACT_ALIASES[key]
        if n in self.by_name:
            return self.by_name[n]
        if bare in self.by_name:
            return self.by_name[bare]
        year = re.search(r"\b(1[89]\d\d|20\d\d)\b", n)
        words = set(bare.split()) - {"the", "of", "and", "act", "ordinance", "order"}
        best, best_score = None, 0.0
        for name, code in self.by_name.items():
            if year and year.group(1) not in code and year.group(1) not in name:
                continue
            w = set(_strip_year(name).split()) - {"the", "of", "and", "act", "ordinance", "order"}
            if not w or not words:
                continue
            score = len(words & w) / len(words | w)
            if score > best_score:
                best, best_score = code, score
        return best if best_score >= 0.6 else None


def candidate_ids(ref: Dict[str, Any], index: ActIndex) -> List[str]:
    """Canonical ids to try for one provision reference from the model."""
    out: List[str] = []
    guess = str(ref.get("id") or "").strip().upper()
    if re.fullmatch(r"[A-Z0-9_]+_(?:SEC|ART|ORD)_[0-9A-Z_]+", guess):
        out.append(guess)
    code = index.resolve(str(ref.get("act") or ""))
    num = re.sub(r"[^0-9A-Za-z]", "", str(ref.get("number") or "")).upper()
    unit = UNIT_CODES.get(str(ref.get("unit") or "").strip().lower(), "")
    if code and num:
        units = [unit] if unit else []
        units += [u for u in ("SEC", "ART") if u not in units]
        out += [f"{code}_{u}_{num}" for u in units if u]
    return list(dict.fromkeys(out))


PROMPT = """You check the research sources for a question on Pakistani law before the answer is written.

QUESTION:
{query}

PROVISIONS ALREADY IN THE SOURCES:
{have}

List up to {n} further provisions of Pakistani statutes that a careful advocate would need to answer this question fully and that are NOT listed above: e.g. the limitation article, the evidence rule (Qanun-e-Shahadat Order), the registration or stamp rule, the procedural provision, the jurisdiction or appeal provision. Only provisions you are confident exist and are directly relevant; list none if the sources are already complete.

Reply with JSON only:
{{"provisions": [{{"act": "Registration Act, 1908", "unit": "section", "number": "17", "id": "REGISTRATION_1908_SEC_17"}}]}}
"id" uses the form ACT_YEAR_SEC_n / ACT_YEAR_ART_n (e.g. LIMITATION_1908_ART_113, QSO_1984_ART_17, TPA_1882_SEC_53A); give your best guess."""


def parse_refs(text: str) -> List[Dict[str, Any]]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except Exception:
        return []
    refs = data.get("provisions") if isinstance(data, dict) else None
    return [r for r in (refs or []) if isinstance(r, dict)][: MAX_EXTRA + 2]


def resolve_refs(refs: Iterable[Dict[str, Any]], index: ActIndex, exists: Callable[[str], bool],
                 have: Sequence[str]) -> List[str]:
    have_set = set(have)
    out: List[str] = []
    for ref in refs:
        for cid in candidate_ids(ref, index):
            if cid in have_set or cid in out:
                break
            if exists(cid):
                out.append(cid)
                break
    return out[:MAX_EXTRA]


_INDEX: Optional[ActIndex] = None


def store_act_index(store: Any) -> ActIndex:
    global _INDEX
    if _INDEX is None:
        names: Dict[str, str] = {}
        for (code, _num), rec in getattr(store, "_by_act_num", {}).items():
            if isinstance(rec, dict) and rec.get("act_name"):
                names.setdefault(code, str(rec["act_name"]))
        _INDEX = ActIndex(names)
    return _INDEX


async def missing_provision_ids(query: str, have_labels: List[str], have_ids: List[str], store: Any,
                                timeout_s: float = 15.0) -> List[str]:
    """Canonical ids of provisions we hold that the answer needs but the pack lacks."""
    try:
        from legal_ai.config import CLAUDE_MODEL, apply_model_compat, get_anthropic_client
        client = get_anthropic_client()
        if client is None:
            return []
        prompt = PROMPT.format(query=query.strip()[:4000], have="\n".join(f"- {h}" for h in have_labels) or "- (none)",
                               n=MAX_EXTRA)
        kwargs = apply_model_compat({"model": CLAUDE_MODEL, "max_tokens": 700, "temperature": 0,
                                     "messages": [{"role": "user", "content": prompt}]})
        msg = await asyncio.wait_for(client.messages.create(**kwargs), timeout=timeout_s)
        text = "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text")
        refs = parse_refs(text)
        ids = resolve_refs(refs, store_act_index(store), lambda c: store.get_by_canonical_id(c) is not None, have_ids)
        logger.info(f"[CoverageCheck] suggested={len(refs)} added={ids}")
        print(f"[CoverageCheck] suggested={len(refs)} added={ids}", flush=True)
        return ids
    except Exception as e:
        logger.warning(f"[CoverageCheck] skipped: {e}")
        return []
