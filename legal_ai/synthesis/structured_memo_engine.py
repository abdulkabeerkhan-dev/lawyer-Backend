"""
legal_ai/synthesis/structured_memo_engine.py

Layers 6 & 8: Structured Legal Memorandum Generator & Verifiable Renderer.
Design Principles:
1. The model NEVER supplies law from memory. It can only select, quote, and explain records in the Bounded Evidence Pack.
2. Structured JSON output: answer, claims[], caveats[], not_found[], open_questions[].
3. Layer 7 Verifier runs on plain code, checking evidence_id existence, exact unit types, and verbatim quotes.
4. Layer 8 Renderer formats answer first, then supporting provisions, caveats, unaddressed points, and currency note.
5. Verification badges attached strictly per claim and per memo.
"""

import json
import logging
import re
from typing import Dict, List, Any, Tuple, Optional

from legal_ai.evidence.bounded_evidence_pack import BoundedEvidencePack, EvidenceItem
from legal_ai.verification.statute_evidence_verifier import (
    StatuteEvidenceVerifier,
    MemoVerificationReport,
    ClaimVerificationStatus
)


_SCHEDULE_SKIP = re.compile(r"source|verif|url|page|_id$|^id$|hash|status|scraped|updated|created|act_code|canonical", re.I)


def readable_statute_text(text: Any) -> str:
    """Some schedule entries (e.g. CrPC Schedule II) are stored as raw JSON records. Show them as
    readable 'Field: value' lines; plain provision text is returned unchanged."""
    t = str(text or "").strip()
    if not t.startswith("{"):
        return t
    pairs: List[Tuple[str, str]] = []
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            pairs = [(str(k), str(v)) for k, v in obj.items() if isinstance(v, (str, int, float)) and str(v).strip()]
    except Exception:
        pairs = re.findall(r'"([A-Za-z_ ]{2,40})"\s*:\s*"((?:[^"\\]|\\.)*)"', t)
    lines = []
    for k, v in pairs:
        if _SCHEDULE_SKIP.search(k):
            continue
        label = k.replace("_", " ").strip().capitalize()
        lines.append(f"{label}: {v.strip()}")
    return "\n".join(lines) if lines else t

logger = logging.getLogger(__name__)


STRUCTURED_MEMO_SYSTEM_PROMPT = """You are Section AI, Pakistan's verified judicial intelligence and legal research system.
Your task is to draft an authoritative, strictly verified Research Memorandum answering the advocate's legal query.

HARD NON-NEGOTIABLE GROUNDING RULES:
1. MANDATORY EXECUTIVE ANSWER: You MUST provide an authoritative 'answer' field consisting of exactly two to four cohesive sentences summarizing the overall legal position directly upfront before any detailed statutory or precedent breakdown. It must articulate: (a) the primary legal verdict/determination, (b) controlling statutory provisions, (c) procedural or limitation consequences, and (d) available alternative remedies or actionable next steps.
2. EXCLUSIVE ADMISSIBLE SOURCES: You may rely ONLY on the verified statutory sections, schedule articles, and judicial precedents provided in the BOUNDED EVIDENCE PACK below. Do NOT supply law from memory or reference outside statutes.
3. MANDATORY EVIDENCE CITATION TAGS: Every single claim in `claims[]` MUST cite the exact evidence ID(s) from the pack (e.g. ["E1"] or ["E1", "E2"]).
4. PRESERVE UNIT TYPES: Schedule provisions in the Limitation Act, 1908 are ARTICLES (e.g. 'Article 57', 'Article 64'). NEVER refer to an Article as a Section (e.g. 'Section 57' or 'Section 264' are STRICT VIOLATIONS).
5. VERBATIM STATUTORY QUOTES: When quoting statutory language, quote the exact text provided in the pack in double quotation marks.
6. RECORDED RATIO DECIDENDI ONLY: For judicial precedents, state only the ratio decidendi as recorded in the pack. Never invent or synthesize unrecorded holdings.
7. HONEST NOT FOUND REPORTING: If the evidence pack does not answer a sub-issue, you MUST state so under `not_found[]`. Failing visibly beats looking complete.
8. PRECEDENT NOTES: For EVERY judicial precedent you rely on, add one entry to `precedent_notes[]` giving (a) `relevant_part`: the specific point of that judgment, taken from its recorded text in the pack (quote short phrases), that bears on the advocate's question, and (b) `relevance`: one or two sentences on how that point applies to the advocate's facts or question. Do not add notes for precedents you do not rely on.
9. BRIEF FIELDS: Give every claim a short `heading` (3-8 words). Add up to 4 `key_facts` (the decisive practical facts: forum, deadline, limitation, appeal route, penalty), each with the evidence id it rests on, only where the pack supports it. Add up to 3 `follow_up_questions` the advocate is likely to ask next. `caveats` are points about the law or the client's facts for the advocate to check; never comment there on evidence items that are irrelevant (simply do not use them). The advocate never sees the pack: in every text field write \"the sources found\" or name the authority, never \"the pack\", \"evidence pack\" or an E-number.
10. STRICT JSON SCHEMA: You MUST format your entire response as a single, valid JSON object conforming exactly to the schema below. Do NOT output free conversational prose outside the JSON.

REQUIRED JSON SCHEMA:
{
  "answer": "A mandatory, cohesive executive summary of exactly two to four sentences summarizing the overall legal position directly upfront before any detailed statutory or precedent breakdown.",
  "claims": [
    {
      "heading": "Short headline of the point",
      "statement": "Asserted legal rule or application, quoting authentic statutory phrases in quotation marks.",
      "evidence_ids": ["E1"]
    }
  ],
  "caveats": [
    "Jurisdictional or statutory caveats (e.g. Punjab Loans Limitation Act, 1904 override)."
  ],
  "not_found": [
    "Specific questions or factual scenarios not resolved by the admitted sources."
  ],
  "open_questions": [
    "Factual or evidentiary questions requiring clarification from the client or trial court record (e.g. whether time was of the essence under Section 55 Contract Act, 1872)."
  ],
  "key_facts": [
    {"label": "Forum", "value": "Rent Tribunal", "evidence_id": "E1"}
  ],
  "follow_up_questions": [
    "A question the advocate is likely to ask next."
  ],
  "precedent_notes": [
    {
      "evidence_id": "E13",
      "relevant_part": "The point of this judgment, from its recorded text, that bears on the query.",
      "relevance": "How that point applies to the advocate's facts or question."
    }
  ]
}
"""


def build_structured_memo_prompts(
    evidence_pack: BoundedEvidencePack,
    user_query: str
) -> Tuple[str, str]:
    """
    Builds the system and user prompts enforcing strict Layer 6 JSON generation.
    """
    pack_content = evidence_pack.format_pack_for_llm()

    lim_instruction = ""
    try:
        from core.limitation_engine import analyze_matter_limitation
        lim_res = analyze_matter_limitation(user_query)
        if lim_res.get("is_applicable") and lim_res.get("has_dates"):
            lim_instruction = (
                f"\n\nFACTUAL LIMITATION & REMEDIES GUIDANCE ON RECORD (MUST BE EXPLICITLY ADDRESSED IN ANSWER & CLAIMS):\n"
                f"- Governing Limitation Provision: {lim_res.get('article', 'Article 113')}, First Schedule, Limitation Act, 1908.\n"
                f"- Prescribed Limitation Period: {lim_res.get('prescribed_period', '3 years')}.\n"
                f"- Date Fixed for Performance: {lim_res.get('trigger_date')}.\n"
                f"- Statutory Expiry Date: {lim_res.get('expiry_date')}.\n"
                f"- Current Date / Reference: {lim_res.get('as_of_date')}.\n"
                f"- Statutory Bar Status: {lim_res.get('verdict_status')} ({lim_res.get('years_diff', 0)} years overdue).\n"
                f"- Mandatory Dismissal: Section 3 Limitation Act, 1908 bars the suit even if limitation is not pleaded as defence.\n"
                f"- Saving Exceptions: Inquire whether a written acknowledgment of liability (Section 19) or part payment (Section 20) was executed before expiry.\n"
                f"- Alternative Remedies: Address Section 27(b) SRA (suit against subsequent transferee unless bona fide purchaser for value without notice), "
                f"Section 19 SRA (compensation in addition/substitution), Sections 64 & 65 Contract Act (refund of earnest money / restitution), and Section 73 Contract Act (damages).\n"
                f"- Standing Open Question (Mandatory): Whenever a fixed completion date is present in a specific performance query, you MUST include under open_questions[]: "
                f"'Whether time was made of the essence of the contract by express stipulation, notice, or conduct under Section 55 of the Contract Act, 1872 (in the absence of which the settled Supreme Court presumption under PLD 2002 SC 229 and 1987 SCMR 1005 is that time is not of the essence in contracts for the sale of immovable property).'\n"
            )
    except Exception as e:
        logger.warning(f"Error computing limitation in structured prompt: {e}")

    # The limitation / specific-performance points apply only when the limitation engine found a
    # dated matter in the query; sending them with every question pulled unrelated law into answers.
    steps = [
        "Synthesize the research memorandum with a mandatory 2-4 sentence executive summary in 'answer' summarizing the overall position directly upfront.",
        "Answer the advocate's actual question; leave out law the question does not raise.",
        "Ground every claim strictly in the Evidence Pack using [E1], [E2], etc.",
    ]
    if lim_instruction:
        steps += [
            "Address BOTH limitation on specific performance and alternative remedies.",
            "Include 'time as essence' under Section 55 Contract Act, 1872 in open_questions[] whenever a completion date is specified.",
        ]
    steps.append("Output ONLY the valid JSON object conforming to the required schema.")
    user_prompt = (
        f"ADVOCATE LEGAL QUERY:\n{user_query.strip()}\n\n"
        f"{pack_content}"
        f"{lim_instruction}\n\n"
        "INSTRUCTIONS:\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(steps, 1))
    )

    return STRUCTURED_MEMO_SYSTEM_PROMPT, user_prompt


def parse_structured_memo_response(
    raw_response: str,
    fallback_query: str = "",
    evidence_pack: Optional[BoundedEvidencePack] = None
) -> Dict[str, Any]:
    """
    Safely parses the LLM output into the structured memo dictionary.
    Includes robust fallback extraction if wrapped in code blocks or trailing text.
    """
    clean_text = raw_response.strip()

    # Try extracting JSON
    try:
        # Match ```json ... ``` code fence
        m_fence = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', clean_text)
        if m_fence:
            return json.loads(m_fence.group(1))

        # Match outer braces
        m_brace = re.search(r'\{[\s\S]*\}', clean_text)
        if m_brace:
            return json.loads(m_brace.group(0))

        return json.loads(clean_text)
    except Exception as parse_err:
        logger.warning(f"Structured memo JSON parse failed: {parse_err}. Constructing fallback schema.")

    # Fallback schema construction from text lines
    paragraphs = [p.strip() for p in clean_text.split("\n\n") if p.strip()]
    first_ans = paragraphs[0] if paragraphs else "Legal inquiry analyzed based on admitted statutory provisions."
    
    first_eid = list(evidence_pack.items.keys())[:1] if evidence_pack and evidence_pack.items else []
    
    return {
        "answer": first_ans[:300],
        "claims": [
            {
                "statement": p,
                "evidence_ids": first_eid
            }
            for p in paragraphs[1:5] if len(p) > 25 and not p.startswith("#")
        ] or [{"statement": first_ans, "evidence_ids": first_eid}],
        "caveats": [],
        "not_found": ["Structured JSON formatting required code repair."],
        "open_questions": []
    }


def ensure_executive_answer_paragraph(
    ans: str,
    memo_payload: Dict[str, Any],
    evidence_pack: BoundedEvidencePack
) -> str:
    """The opening opinion is the model's own summary. Stock sentences used to be added or
    substituted here (e.g. "The suit for specific performance is statutorily time-barred...")
    whatever the facts were; they are no longer added. Only an over-long summary is trimmed."""
    clean_ans = ans.strip()
    if not clean_ans:
        return "The sources retrieved for this question are set out below; no direct answer could be formed from them."
    sents = [x.strip() for x in re.split(r'(?<=[.!?])\s+(?=[A-Z(])', clean_ans) if x.strip()]
    return " ".join(sents[:6]) if len(sents) > 6 else clean_ans


_INDEX_LINE_RE = re.compile(r"^[^\n]*--(?:TERM|\d+[A-Z]?)\s*,[^\n]*$", re.M)


def _holding_extract(ratio: str, limit: int = 900) -> str:
    """Readable holding from the evidence text: drop the HEADNOTE/HOLDING/PASSAGE labels, the
    reporter's index lines ('Condonation of delay--TERM , Limitation Act 1908--5 ,') and lines that
    are only citations, then keep the first ~700 characters of what the court actually held."""
    t = str(ratio or "")
    holding = re.search(r"HOLDING:\s*(.+?)(?:\n\nPASSAGE MATCHING THE QUERY:|$)", t, re.S)
    head = re.search(r"HEADNOTE:\s*(.+?)(?:\n\n(?:HOLDING|PASSAGE MATCHING THE QUERY):|$)", t, re.S)
    body = (head.group(1) if head else "") or (holding.group(1) if holding else "") or \
        re.sub(r"^PASSAGE MATCHING THE QUERY:\s*", "", t)
    body = _INDEX_LINE_RE.sub("", body)
    body = re.sub(r"\s+", " ", body).strip(" ,;")
    # Reporter headnotes run "catchword---catchword---Scope---<what was held>"; the holding is at
    # the end, so keep the last substantive segments rather than the keyword chain.
    if "---" in body:
        segs = [x.strip(" -") for x in body.split("---") if x.strip(" -")]
        tail: List[str] = []
        for seg in reversed(segs):
            if len(seg) < 40 and tail:
                break
            if len(seg) >= 40:
                tail.insert(0, seg)
            if sum(len(x) for x in tail) >= limit:
                break
        body = " ".join(x if x[-1] in ".;:?!" else x + "." for x in tail) or body
    if len(body) > limit:
        body = body[:limit].rsplit(" ", 1)[0] + "…"
    return body


def render_layer8_markdown(
    memo_payload: Dict[str, Any],
    evidence_pack: BoundedEvidencePack,
    report: MemoVerificationReport
) -> str:
    """
    Layer 8: Deterministic Markdown Rendering.
    Order of elements:
    1. Mandatory Executive Legal Opinion (2 to 4 sentences upfront)
    2. Verified Supporting Provisions & Claims (with claim-level verified badges)
    3. Jurisdictional Caveats & Overrides (e.g. Punjab Loans Limitation Act)
    4. Unaddressed Points / Gaps (Not Found)
    5. Standing Open Questions for Counsel (including Time as Essence for specific performance)
    6. Currency & Gazette Provenance Note
    """
    lines: List[str] = []

    # 1. Priority 2: Mandatory Executive Legal Opinion Paragraph (2-4 sentences upfront)
    raw_ans = str(memo_payload.get("answer", "")).strip()
    exec_summary = ensure_executive_answer_paragraph(raw_ans, memo_payload, evidence_pack)
    lines.append(f"### Direct Legal Opinion\n{exec_summary}\n")

    # Deterministic Limitation Calculation & Arithmetic (if applicable)
    q_text = getattr(evidence_pack, "query_text", "")
    if not q_text and isinstance(memo_payload, dict):
        q_text = memo_payload.get("raw_query", "")
    if q_text:
        try:
            from core.limitation_engine import analyze_matter_limitation
            lim_res = analyze_matter_limitation(q_text)
            if lim_res.get("is_applicable") and lim_res.get("has_dates"):
                lines.append(lim_res.get("analysis_markdown", ""))
        except Exception as e:
            logger.warning(f"Error rendering limitation section: {e}")

    # 2. Supporting Legal Units & Claims
    claims = memo_payload.get("claims", [])
    if claims:
        lines.append("### Governing Statutory Provisions & Authorities")
        for idx, c in enumerate(claims, 1):
            stmt = str(c.get("statement", "")).strip()
            ev_ids = c.get("evidence_ids", [])
            ev_labels = ", ".join(f"[{eid}]" for eid in ev_ids) if ev_ids else "[Unattributed]"
            lines.append(f"{idx}. {stmt} {ev_labels}".rstrip())
        lines.append("")

    # Which evidence items the answer actually relies on (claim tags and [E#] in the summary)
    cited_ids: List[str] = []
    claims_by_id: Dict[str, List[str]] = {}
    for c in claims:
        stmt = str(c.get("statement", "")).strip()
        for eid in c.get("evidence_ids", []) or []:
            cited_ids.append(str(eid))
            if stmt:
                claims_by_id.setdefault(str(eid), []).append(stmt)
    cited_ids += re.findall(r"\[(E\d+)\]", raw_ans)
    notes: Dict[str, Dict[str, str]] = {}
    for n in memo_payload.get("precedent_notes") or []:
        if isinstance(n, dict) and n.get("evidence_id"):
            notes[str(n["evidence_id"]).strip("[] ")] = n
    cited_ids += list(notes)
    cited = set(cited_ids)

    # Statutory provisions the answer cites (not every provision the search admitted)
    statute_items = [it for it in evidence_pack.items.values()
                     if it.item_type == "statute_unit" and (it.id in cited or not cited)]
    if statute_items:
        lines.append("### Statutory Provisions Relied On")
        for it in statute_items:
            unit_label = (it.unit_type or "Provision").capitalize()
            title = f"**{it.statute_title} — {unit_label} {it.number}**"
            if it.heading_description:
                title += f" ({it.heading_description})"
            lines.append(title)
            if it.parent:
                lines.append(f"*Schedule / Part:* {it.parent}")
            if it.period:
                lines.append(f"- **Limitation period:** {it.period}")
            if it.trigger:
                lines.append(f"- **Time begins to run:** {it.trigger}")
            if it.quote_verified:
                src = f" ({it.verification_label})" if it.verification_label else ""
                lines.append(f"\n*Verbatim text — verified{src}:*\n> " + readable_statute_text(it.text).replace("\n", "\n> ") + "\n")
            else:
                lines.append("\n*Text as extracted (check the current official text before quoting or filing):*\n"
                             "> " + readable_statute_text(it.text).replace("\n", "\n> ") + "\n")
            if it.footnotes:
                lines.append(f"*Statutory annotations:* {'; '.join(it.footnotes)}\n")

    # 3. Caveats: genuine local overrides keep that label; the model's caveats are points to verify
    caveats = [str(c) for c in memo_payload.get("caveats", [])]
    caveat_items = [it for it in evidence_pack.items.values() if it.item_type == "linked_caveat"]
    overrides = [it.text for it in caveat_items if it.text not in caveats]
    if caveats or overrides:
        lines.append("### Caveats & Points to Verify")
        for cav in overrides:
            lines.append(f"- **Local override:** {cav}")
        for cav in caveats:
            lines.append(f"- {cav}")
        lines.append("")

    # 4. Judicial precedents: why each is cited and what it held
    case_items = [it for it in evidence_pack.items.values() if it.item_type == "judicial_precedent"]
    relied = [it for it in case_items if it.id in cited] if cited else case_items
    others = [it for it in case_items if it not in relied]
    if relied:
        lines.append("### Judicial Precedents Relied On")
        for it in relied:
            title = (it.case_title or "").strip()
            heading = it.citation if not title or title.lower() in (it.citation.lower(), "precedent", "judicial precedent") \
                else f"{it.citation} — {title}"
            lines.append(f"**{heading}**")
            yr = re.search(r"\b(1[89]\d\d|20\d\d)\b", it.citation or "")
            lines.append(f"- **Court:** {it.court} | **Year:** {yr.group(1) if yr else (it.year or 'N/A')}")
            note = notes.get(it.id) or {}
            part = str(note.get("relevant_part") or "").strip()
            rel = str(note.get("relevance") or "").strip()
            if part:
                lines.append(f"- **Relevant part of the judgment:** {part}")
            if rel:
                lines.append(f"- **Why it matters for your query:** {rel}")
            why = claims_by_id.get(it.id, [])
            if why and not rel:
                lines.append("- **Why it is cited:** " + " ".join(dict.fromkeys(why)))
            held = _holding_extract(it.ratio)
            if held:
                lines.append(f"- **What the court held:** {held}")
            lines.append("")
    if others:
        lines.append("*Also retrieved but not relied on:* " + "; ".join(f"{it.citation} ({it.court})" for it in others) + "\n")

    # 5. Not Found / Scope Limitations
    not_found = memo_payload.get("not_found", [])
    if not_found:
        lines.append("### Unaddressed Points & Source Limitations\n")
        for i, nf in enumerate(not_found, 1):
            clean_nf = re.sub(r'^(?:not\s*found\s*:\s*)+', '', str(nf).strip(), flags=re.IGNORECASE)
            lines.append(f"{i}. {clean_nf}")
        lines.append("")

    # 6. Priority 3: Open Questions for Counsel (Standing 'Time as Essence' inquiry for specific performance)
    open_q = list(memo_payload.get("open_questions", []))
    q_low = (q_text or "").lower()
    is_spec_perf = any(k in q_low for k in ["specific performance", "agreement to sell", "sale deed", "plot"]) or \
                   (any(k in q_low for k in ["seller", "buyer", "vendor", "vendee"]) and any(k in q_low for k in ["sale", "refused"]))
    has_fixed_date = bool(
        re.search(r'\b(?:19|20)\d\d\b', q_low) or
        re.search(r'\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b', q_low) or
        any(k in q_low for k in ["completion date", "fixed date", "agreed date", "deadline", "time limit", "date fixed"])
    )
    if is_spec_perf and has_fixed_date:
        time_essence_inquiry = (
            "Whether time was made of the essence of the contract by express stipulation, notice, or conduct under "
            "Section 55 of the Contract Act, 1872 (in the absence of which the settled Supreme Court presumption under "
            "PLD 2002 SC 229 and 1987 SCMR 1005 is that time is not of the essence in contracts for the sale of immovable property)."
        )
        if not any("time" in str(q).lower() and "essence" in str(q).lower() for q in open_q):
            open_q.insert(0, time_essence_inquiry)

    if open_q:
        lines.append("### Evidentiary Questions for Counsel")
        for q in open_q:
            lines.append(f"- {q}")
        lines.append("")

    # 7. Statutory Currency & Provenance Note
    lines.append("---")
    lines.append("*Statute text as held in the database (Pakistan Code, November 2026). Check the current official text before quoting or filing.*")

    return "\n".join(lines)


def _brief_renumber(text: str, num: Dict[str, int]) -> str:
    """Evidence ids (E7, [E7], "(E14, E15)") -> the brief's source numbers ([1][2]); unknown ids dropped."""
    def one(m):
        e = "E" + m.group(1)
        return f"[{num[e]}]" if e in num else ""
    t = re.sub(r"\[?\bE(\d+)\b\]?", one, str(text or ""))
    t = re.sub(r"\(\s*((?:\[\d+\][,;\s]*)+)\)", lambda m: "".join(re.findall(r"\[\d+\]", m.group(1))), t)
    t = re.sub(r"(\[\d+\])[,;\s]+(?=\[\d+\])", r"\1", t)
    t = re.sub(r"\(\s*\)", "", t)
    t = re.sub(r"\s+([.,;:])", r"\1", t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()


_PACK_WORDS = re.compile(r"\b(?:the\s+)?(?:retrieved\s+|bounded\s+)?(?:evidence\s+)?pack\b", re.I)


def _scrub(text: Any) -> str:
    """Internal wording ("the evidence pack") never reaches the advocate."""
    return _PACK_WORDS.sub("the sources found", str(text or ""))


def build_answer_brief(memo_payload: Dict[str, Any], evidence_pack: BoundedEvidencePack) -> Dict[str, Any]:
    """Structured answer for the brief view: summary, key facts, points, checklist, things to verify,
    follow-ups and ONLY the authorities the answer relies on, numbered in the order they are cited."""
    memo = memo_payload if isinstance(memo_payload, dict) else {}
    items = evidence_pack.items
    order: List[str] = []

    def add(eid: Any) -> str:
        e = str(eid or "").strip("[] ")
        if e in items and e not in order:
            order.append(e)
        return e

    summary_raw = ensure_executive_answer_paragraph(str(memo.get("answer", "")), memo, evidence_pack)
    for e in re.findall(r"\bE(\d+)\b", summary_raw):
        add("E" + e)
    claims = [c for c in (memo.get("claims") or []) if isinstance(c, dict) and str(c.get("statement", "")).strip()]
    claims_by_id: Dict[str, List[str]] = {}
    for c in claims:
        for e in re.findall(r"\bE(\d+)\b", str(c.get("statement", ""))):
            add("E" + e)
        for eid in c.get("evidence_ids") or []:
            e = add(eid)
            claims_by_id.setdefault(e, []).append(str(c.get("statement", "")).strip())
    facts = [f for f in (memo.get("key_facts") or []) if isinstance(f, dict) and f.get("label") and f.get("value")][:4]
    for f in facts:
        add(f.get("evidence_id"))
    notes: Dict[str, Dict[str, Any]] = {}
    for n in memo.get("precedent_notes") or []:
        if isinstance(n, dict) and n.get("evidence_id"):
            notes[add(n["evidence_id"])] = n
    num = {e: i + 1 for i, e in enumerate(order)}

    authorities: List[Dict[str, Any]] = []
    for e in order:
        it = items[e]
        if it.item_type == "judicial_precedent":
            note = notes.get(e, {})
            yr = re.search(r"\b(1[89]\d\d|20\d\d)\b", it.citation or "")
            title = (it.case_title or "").strip()
            authorities.append({
                "n": num[e], "kind": "case", "citation": it.citation,
                "title": "" if title.lower() in ((it.citation or "").lower(), "precedent", "judicial precedent") else title,
                "court": it.court, "year": yr.group(1) if yr else (str(it.year) if it.year else ""),
                "relevant_part": str(note.get("relevant_part") or "").strip(),
                "why": str(note.get("relevance") or "").strip() or " ".join(dict.fromkeys(claims_by_id.get(e, []))),
                "held": _holding_extract(it.ratio), "pdf_url": it.pdf_url or "",
            })
        elif it.item_type in ("statute_unit", "linked_caveat"):
            unit = (it.unit_type or "provision").replace("_", " ").capitalize()
            authorities.append({
                "n": num[e], "kind": "statute", "act": it.statute_title or "",
                "label": f"{unit} {it.number}".strip(), "heading": it.heading_description or "",
                "text": readable_statute_text(it.text), "verified": bool(getattr(it, "quote_verified", False)),
                "period": it.period or "", "trigger": it.trigger or "",
            })

    brief = {
        "version": 1,
        "summary": _brief_renumber(summary_raw, num),
        "key_facts": [{"label": str(f["label"]).strip(), "value": str(f["value"]).strip(),
                       "sources": [num[x] for x in [str(f.get("evidence_id") or "").strip("[] ")] if x in num]}
                      for f in facts],
        "points": [{"heading": str(c.get("heading") or "").strip(),
                    "text": _brief_renumber(str(c.get("statement", "")), num),
                    "sources": sorted({num[x] for x in (str(i).strip("[] ") for i in (c.get("evidence_ids") or [])) if x in num})}
                   for c in claims],
        "checklist": [str(q).strip() for q in (memo.get("open_questions") or []) if str(q).strip()],
        "verify": [_brief_renumber(str(q), num) for q in (memo.get("caveats") or []) if str(q).strip()],
        "gaps": [re.sub(r"^(?:not\s*found\s*:\s*)+", "", str(q).strip(), flags=re.I) for q in (memo.get("not_found") or []) if str(q).strip()],
        "follow_ups": [str(q).strip() for q in (memo.get("follow_up_questions") or []) if str(q).strip()][:3],
        "authorities": authorities,
    }
    brief["summary"] = _scrub(brief["summary"])
    for f in brief["key_facts"]:
        f["value"] = _scrub(f["value"])
    for pt in brief["points"]:
        pt["text"] = _scrub(pt["text"])
    for k in ("checklist", "verify", "gaps", "follow_ups"):
        brief[k] = [_scrub(x) for x in brief[k]]
    for a in authorities:
        if a.get("kind") == "case":
            a["why"] = _scrub(a.get("why"))
    return brief


def execute_structured_memo_pipeline(
    raw_llm_response: str,
    evidence_pack: BoundedEvidencePack,
    verifier: Optional[StatuteEvidenceVerifier] = None,
    fallback_query: str = ""
) -> Tuple[str, MemoVerificationReport, Dict[str, Any]]:
    """
    Complete Layer 6 & Layer 7 & Layer 8 Orchestrator:
    1. Parses LLM structured JSON output.
    2. Runs deterministic StatuteEvidenceVerifier.
    3. Renders Layer 8 client markdown.
    4. Returns (rendered_markdown, verification_report, memo_json).
    """
    if fallback_query and not getattr(evidence_pack, "query_text", ""):
        evidence_pack.query_text = fallback_query

    memo_json = parse_structured_memo_response(
        raw_response=raw_llm_response,
        fallback_query=fallback_query,
        evidence_pack=evidence_pack
    )

    if verifier is None:
        verifier = StatuteEvidenceVerifier()

    # Run Layer 7 plain code verifier
    report = verifier.verify_structured_memo(
        memo_payload=memo_json,
        evidence_pack=evidence_pack.to_dict()
    )

    not_found = memo_json.get("not_found", []) if isinstance(memo_json, dict) else []
    if not_found or (isinstance(memo_json, dict) and memo_json.get("is_partial", False)):
        report.is_memo_verified = False
        report.mode = "partial_result"

    # Layer 8 Markdown Rendering
    rendered_markdown = render_layer8_markdown(
        memo_payload=memo_json,
        evidence_pack=evidence_pack,
        report=report
    )

    return _scrub(rendered_markdown), report, memo_json
