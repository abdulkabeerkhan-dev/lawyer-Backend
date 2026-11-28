"""Answer layout: precedents say why they are cited and what was held; no stock sentences."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from legal_ai.evidence.bounded_evidence_pack import BoundedEvidencePack
from legal_ai.synthesis.structured_memo_engine import (_holding_extract, ensure_executive_answer_paragraph,
                                                        render_layer8_markdown)

RATIO = ("HEADNOTE: Condonation of delay--TERM , Limitation Act 1908--5 ,\nS. 22---Limitation Act (IX of 1908) "
         "Ss. 29(2) & 5---Scope---Under ordinary law the period of a regular first appeal was ninety days, but under "
         "the Ordinance, a special law, it was thirty days---Application under S. 5 for condonation of delay was "
         "therefore not maintainable.\n\nPASSAGE MATCHING THE QUERY: TARIQ MEHMOOD VS ATLAS BANK 1990 CLC 1105")


def test_holding_is_the_substance_not_the_index():
    held = _holding_extract(RATIO)
    assert held.startswith("Under ordinary law") and held.endswith("not maintainable.")
    assert "--TERM" not in held and "PASSAGE" not in held and "HEADNOTE" not in held


def _render():
    pack = BoundedEvidencePack()
    st = pack.items
    e1 = pack.add_case_precedent(citation="2015 CLD 959", case_title="2015 CLD 959", court="Lahore High Court",
                                 ratio=RATIO, year=2020)
    pack.add_case_precedent(citation="2004 CLD 1361", case_title="X v Y", court="Lahore High Court", ratio="HEADNOTE: a---b")
    memo = {"answer": "An appeal lies within thirty days. [E1]",
            "claims": [{"statement": "Section 5 does not apply to a Section 22 appeal.", "evidence_ids": [e1]}],
            "caveats": ["Other High Courts may differ."]}
    return render_layer8_markdown(memo, pack, object())


def test_precedent_card_says_why_and_what():
    md = _render()
    assert "**2015 CLD 959**" in md and "2015 CLD 959 - 2015 CLD 959" not in md
    assert "**Year:** 2015" in md                                  # from the citation, not the 2020 metadata
    assert "**Why it is cited:** Section 5 does not apply to a Section 22 appeal." in md
    assert "**What the court held:** Under ordinary law" in md
    assert "*Also retrieved but not relied on:* 2004 CLD 1361" in md
    assert "####" not in md and "Local Override" not in md and "Layer 7" not in md


def test_no_stock_sentences_are_added():
    one = "The suit is within time."
    assert ensure_executive_answer_paragraph(one, {}, BoundedEvidencePack()) == one
    sp = "Specific performance may be sought."
    assert ensure_executive_answer_paragraph(sp, {"raw_query": "specific performance agreement to sell"},
                                             BoundedEvidencePack()) == sp


def _pdf(lines):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for ln in lines:
        page.insert_text((72, y), ln, fontsize=10)
        y += 16
    return doc.tobytes()


def test_stored_pdf_boilerplate_is_erased():
    import pymupdf
    from core.pdf_resolver import clean_stored_pdf
    raw = _pdf(["2012 PLD 92 ZAIR ALI VS CHIEF ENGINEER PESHAWAR-HIGH-COURT",
                "Citation Name: 2012 PLD 92 Bookmark this Case",
                "The impugned orders warranted no interference.",
                "Copyrights 2026 by Oratier Technologies (Pvt.) Ltd. This site is developed",
                "(Pvt.) Ltd. Help FAQ's Sitemap",
                "PAKISTAN LAW SITE - OFFICIAL CASE REPORT",
                "Page 3 of 3",
                "Confidential & Official Record - Pakistan Legal Corpus"])
    text = pymupdf.open(stream=clean_stored_pdf(raw), filetype="pdf")[0].get_text()
    for gone in ("Oratier", "Sitemap", "PAKISTAN LAW SITE", "Confidential", "Bookmark this Case"):
        assert gone not in text, gone
    for kept in ("ZAIR ALI", "Citation Name: 2012 PLD 92", "impugned orders", "Page 3 of 3"):
        assert kept in text, kept
    assert clean_stored_pdf(b"not a pdf") == b"not a pdf"


def test_pdf_from_another_court_is_refused():
    from core.case_store import _court_conflict
    head = "80 2012 PLD 92 ZAIR ALI VS CHIEF ENGINEER - SHAMI PESHAWAR-HIGH-COURT JOURNAL: PLD"
    assert _court_conflict(head, "2012_PLD_SC_92") is True
    assert _court_conflict(head, "2012_PLD_PESH_92") is False
    assert _court_conflict(head, "2012_PLD_92") is False


def test_court_coded_id_finds_that_courts_case(monkeypatch):
    import main

    class Q:
        def __init__(self): self.vals = None
        def select(self, *_): return self
        def in_(self, col, vals): self.vals = vals; return self
        def limit(self, *_): return self
        def execute(self):
            rows = [{"case_id": "2012_PLD_KAR_92", "neutral_citation": "PLD 2012 SC 92"},
                    {"case_id": "2012_PLD_PESH_92", "neutral_citation": "PLD 2012 Pesh 92"}]
            return type("R", (), {"data": [r for r in rows if r["neutral_citation"] in self.vals]})()

    class SB:
        def table(self, name): return Q()
    monkeypatch.setattr(main, "supabase", SB())
    assert main.lookup_court_coded_citation("2012_PLD_SC_92")["neutral_citation"] == "PLD 2012 SC 92"
    assert main.lookup_court_coded_citation("2012_PLD_PESH_92")["neutral_citation"] == "PLD 2012 Pesh 92"
    assert main.lookup_court_coded_citation("2012_PLD_92") is None


def test_precedent_note_explains_relevance_to_the_query():
    pack = BoundedEvidencePack()
    e1 = pack.add_case_precedent(citation="2012 SCMR 91", case_title="A v B", court="Supreme Court of Pakistan",
                                 ratio="HEADNOTE: x---Tenant bound to pay the rent fixed by the Rent Controller.")
    memo = {"answer": "Eviction lies for default. [E1]", "claims": [],
            "precedent_notes": [{"evidence_id": e1,
                                 "relevant_part": "the tenant was bound to pay the rent fixed by the Rent Controller",
                                 "relevance": "Your tenant has not paid the fixed rent for three months, so default is made out."}]}
    md = render_layer8_markdown(memo, pack, object())
    assert "**Relevant part of the judgment:** the tenant was bound to pay" in md
    assert "**Why it matters for your query:** Your tenant has not paid" in md
    assert "**What the court held:**" in md


def test_brief_numbers_only_relied_authorities():
    from legal_ai.synthesis.structured_memo_engine import build_answer_brief
    pack = BoundedEvidencePack()
    c1 = pack.add_case_precedent(citation="2012 SCMR 91", case_title="2012 SCMR 91", court="Supreme Court of Pakistan",
                                 ratio="HEADNOTE: x---Default held proved and ejectment ordered.")
    c2 = pack.add_case_precedent(citation="PLD 2025 SC 582", case_title="AI case", court="Supreme Court of Pakistan",
                                 ratio="HEADNOTE: AI in adjudication.")
    memo = {"answer": "Default is made out on the facts (E1).",
            "claims": [{"heading": "Default without notice", "statement": "No demand notice is needed.", "evidence_ids": [c1]}],
            "key_facts": [{"label": "Forum", "value": "Rent Tribunal", "evidence_id": c1}],
            "open_questions": ["What are the arrears?"], "caveats": ["Check the agreement (E1)."],
            "not_found": ["Not found: limitation period"], "follow_up_questions": ["Is registration mandatory?"],
            "precedent_notes": [{"evidence_id": c1, "relevant_part": "default held proved", "relevance": "Your tenant has not paid."}]}
    b = build_answer_brief(memo, pack)
    assert b["summary"] == "Default is made out on the facts [1]."
    assert [a["citation"] for a in b["authorities"]] == ["2012 SCMR 91"]          # the AI case is not shown
    a = b["authorities"][0]
    assert a["n"] == 1 and a["title"] == "" and a["year"] == "2012" and a["why"] == "Your tenant has not paid."
    assert b["points"] == [{"heading": "Default without notice", "text": "No demand notice is needed.", "sources": [1]}]
    assert b["key_facts"][0]["sources"] == [1] and b["verify"] == ["Check the agreement [1]."]
    assert b["gaps"] == ["limitation period"] and b["follow_ups"] == ["Is registration mandatory?"]


def test_schedule_json_text_is_readable():
    from legal_ai.synthesis.structured_memo_engine import readable_statute_text

    raw = '{"section": "489-F", "bailable": "Not bailable", "source_url": "https://x", "verification_status": "VERIFIED"}'
    out = readable_statute_text(raw)
    assert out == "Section: 489-F\nBailable: Not bailable"
    assert readable_statute_text("Whoever dishonestly issues") == "Whoever dishonestly issues"


def test_internal_pack_wording_is_scrubbed():
    from legal_ai.synthesis.structured_memo_engine import _scrub

    assert _scrub("No deadline stated in the pack; move now") == "No deadline stated in the sources found; move now"
    assert _scrub("The evidence pack gives no period") == "the sources found gives no period" or "sources found" in _scrub("The evidence pack gives no period")


def test_rendered_markdown_has_no_pack_wording():
    from legal_ai.synthesis.structured_memo_engine import _scrub
    assert "pack" not in _scrub("although the pack also shows the parallel clause").lower()
