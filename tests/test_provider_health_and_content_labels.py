import base64
import json
from pathlib import Path

from core.content_classification import classify_judgment_content
from core.pdf_resolver import fetch_storage_pdf_bytes
from core.provider_ledger import ProviderHealthLedger, ProviderStatus
from core import case_store
from legal_ai.statutes.statute_injector import StatuteInjector


def test_provider_ledger_marks_degraded_and_redacts_credentials():
    ledger = ProviderHealthLedger()
    ledger.record(
        "dense_conceptual",
        "Pinecone",
        ProviderStatus.PROVIDER_DOWN,
        message="Authorization: Bearer abc123",
    )

    result = ledger.to_dict()
    assert result["status"] == "degraded"
    assert result["events"][0]["status"] == "PROVIDER_DOWN"
    assert "abc123" not in result["events"][0]["message"]


def test_headnote_is_not_classified_as_a_full_judgment():
    assert classify_judgment_content(
        {
            "full_text": "Headnote\nA short editorial summary of the case.",
            "content_level": "full_judgment",
        }
    ) == "headnote_only"
    assert classify_judgment_content({"full_text": ""}) == "unknown"


def test_article_113_is_structured_and_not_quotable():
    """A Limitation Act article is a First Schedule row: the injector gives its description, period
    and starting point, labelled as a schedule entry, never as verbatim bare-act prose."""
    result = StatuteInjector().inject_statutory_framework(
        {"statutory_provisions": ["Article 113 Limitation Act"]}
    )
    block = result["statute_block"]
    article_start = block.index("--- PROVISION: Article 113")
    article_end = block.find("--- PROVISION:", article_start + 1)
    article_block = block[article_start:article_end if article_end >= 0 else None]
    assert "Limitation Act First Schedule entry" in article_block
    assert "Verbatim Bare-Act Text in Force:" not in article_block
    assert "Three years" in article_block
    assert "Subject / Title: For specific performance of a contract" in article_block
    assert "1[" not in article_block


def test_r2_pdf_lookup_uses_journal_year_and_page(monkeypatch):
    import io
    import zipfile
    expected_pdf = b"%PDF-1.7 test"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("1.pdf", expected_pdf)
    captured = {}

    def fake_bundle(key):
        captured["key"] = key
        return buf.getvalue()

    monkeypatch.setattr("legal_ai.storage.r2_text_store.r2_configured", lambda: True)
    monkeypatch.setattr(case_store, "_read_bundle", fake_bundle)

    result = case_store.get_case_pdf_bytes(
        "PLD 2020 SC 1",
        target_year="2020",
        target_journal="PLD",
        target_page="1",
    )

    assert result == expected_pdf
    assert captured["key"] == "pdfs/v1/PLD/2020/0.zip"
    # a page without a PDF in its bundle returns None
    assert case_store.get_case_pdf_bytes("2020_PLD_2") is None


def test_pdf_resolver_passes_case_id_as_first_pdf_store_argument(monkeypatch):
    captured = {}
    monkeypatch.setattr("core.pdf_resolver.os.path.isdir", lambda _: False)

    def fake_get_pdf(case_id, **kwargs):
        captured["case_id"] = case_id
        captured.update(kwargs)
        return b"%PDF-1.7 test"

    monkeypatch.setattr(case_store, "get_case_pdf_bytes", fake_get_pdf)

    result = fetch_storage_pdf_bytes(None, "PLD", "2020", "1", "2020_PLD_1")

    assert result == b"%PDF-1.7 test"
    assert captured == {
        "case_id": "2020_PLD_1",
        "target_year": "2020",
        "target_journal": "PLD",
        "target_page": "1",
    }
