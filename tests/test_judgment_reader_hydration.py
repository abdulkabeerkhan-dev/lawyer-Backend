import os

os.environ.setdefault("ENVIRONMENT", "test")


def test_empty_record_is_rebuilt_from_index(monkeypatch):
    import main
    import legal_ai.storage.text_hydration as th

    body = "The Supreme Court held that the plaintiff must show readiness. " * 80

    def fake_fetch(wanted, timeout_s=5.0):
        return {w: {"full_text": body, "headnote": "Specific performance---readiness", "ratio_decidendi": ""} for w in wanted}

    monkeypatch.setattr(th, "fetch_case_texts", fake_fetch)
    rec = {"neutral_citation": "PLD 2019 SC 704", "court_name": "Supreme Court of Pakistan", "full_text": "",
           "content_status": "unavailable", "content_level": "unknown"}
    out = main.hydrate_judgment_from_index(rec)
    assert out["full_text"] == body
    assert out["content_status"] == "available" and out["content_level"] == "full_judgment"
    assert out["headnote"].startswith("Specific performance")


def test_record_with_text_is_left_alone(monkeypatch):
    import main
    import legal_ai.storage.text_hydration as th
    monkeypatch.setattr(th, "fetch_case_texts", lambda *a, **k: (_ for _ in ()).throw(AssertionError("not called")))
    rec = {"neutral_citation": "2023 SCMR 1977", "full_text": "already here"}
    assert main.hydrate_judgment_from_index(rec)["full_text"] == "already here"
