from legal_ai.query_engine.coverage_check import ActIndex, candidate_ids, parse_refs, resolve_refs
from legal_ai.query_engine.named_provisions import provisions_for_topics

NAMES = {
    "REGISTRATION_1908": "Registration Act, 1908",
    "QSO_1984": "Qanun-e-Shahadat Order, 1984 (QSO)",
    "TPA_1882": "TPA 1882",
    "LIMITATION_1908": "Limitation Act, 1908",
    "NIA_1881": "Negotiable Instruments Act, 1881",
}
EXISTING = {"REGISTRATION_1908_SEC_17", "QSO_1984_ART_17", "TPA_1882_SEC_53A", "LIMITATION_1908_ART_113", "NIA_1881_SEC_138"}


def test_act_names_and_aliases_resolve():
    idx = ActIndex(NAMES)
    assert idx.resolve("Registration Act, 1908") == "REGISTRATION_1908"
    assert idx.resolve("Qanun-e-Shahadat Order, 1984") == "QSO_1984"
    assert idx.resolve("Transfer of Property Act, 1882") == "TPA_1882"
    assert idx.resolve("the Limitation Act") == "LIMITATION_1908"
    assert idx.resolve("Sale of Goods Act, 1930") is None


def test_refs_resolve_to_existing_ids_only():
    idx = ActIndex(NAMES)
    refs = parse_refs('''{"provisions": [
      {"act": "Limitation Act, 1908", "unit": "article", "number": "113", "id": "LIMITATION_1908_ART_113"},
      {"act": "Registration Act, 1908", "unit": "section", "number": "17"},
      {"act": "Qanun-e-Shahadat Order, 1984", "unit": "article", "number": "17", "id": "QSO_ART_17"},
      {"act": "Transfer of Property Act", "unit": "section", "number": "53-A"},
      {"act": "Imaginary Act, 1999", "unit": "section", "number": "1"}]}''')
    out = resolve_refs(refs, idx, EXISTING.__contains__, have=["LIMITATION_1908_ART_113"])
    assert out == ["REGISTRATION_1908_SEC_17", "QSO_1984_ART_17", "TPA_1882_SEC_53A"]


def test_bad_json_gives_nothing():
    assert parse_refs("no json here") == []
    assert candidate_ids({"act": "", "number": ""}, ActIndex(NAMES)) == []


def test_oral_sale_topic_pulls_limitation_evidence_and_registration():
    ids = provisions_for_topics("Is a verbal agreement to sell land enforceable in Pakistan?")
    for cid in ("LIMITATION_1908_ART_113", "REGISTRATION_1908_SEC_17", "QSO_1984_ART_17", "TPA_1882_SEC_53A"):
        assert cid in ids


def test_topic_anchors_survive_a_long_planner_list():
    from legal_ai.query_engine.named_provisions import anchored_ids
    planned = [f"CPC_1908_SEC_{i}" for i in range(1, 19)]
    ids = anchored_ids("Is a verbal agreement to sell land enforceable?", planned, lambda c: True)
    assert ids.index("LIMITATION_1908_ART_113") < 12


def test_provisions_cited_by_judgments_are_found():
    from legal_ai.query_engine.coverage_check import provisions_cited_in
    idx = ActIndex({"PPC_1860": "Pakistan Penal Code (PPC), 1860", "QSO_1984": "Qanun-e-Shahadat Order, 1984 (QSO)",
                    "REGISTRATION_1908": "Registration Act, 1908", "SRA_1877": "SRA 1877"})
    have = {"PPC_1860_SEC_467", "PPC_1860_SEC_471", "QSO_1984_ART_95", "REGISTRATION_1908_SEC_33", "SRA_1877_SEC_42"}
    texts = ["Ss. 467 & 471, P.P.C.---Bail---presumption under Art. 95 of Qanun-e-Shahadat and Section 33(4) of the Registration Act, 1908",
             "suit under section 42 of the Specific Relief Act"]
    out = provisions_cited_in(texts, idx, have.__contains__, ["PPC_1860_SEC_471"], limit=8)
    assert set(out) == {"PPC_1860_SEC_467", "QSO_1984_ART_95", "REGISTRATION_1908_SEC_33", "SRA_1877_SEC_42"}


def test_fraudulent_transfer_and_female_heir_topics():
    ids = provisions_for_topics("My client's ex-husband gifted his house to his brother while her maintenance suit was pending")
    assert "TPA_1882_SEC_53" in ids
    ids = provisions_for_topics("Challenge by female legal heir to fraudulent relinquishment deed or Tamleek")
    assert "QSO_1984_ART_117" in ids and "SRA_1877_SEC_42" in ids
    assert "TPA_1882_SEC_53" not in provisions_for_topics("What are the grounds for bail under CrPC?")
