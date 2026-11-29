"""Which live services this test run can reach. Tests that need one skip (with the reason) when it
is unreachable, e.g. in a sandbox without database, index or model credentials, instead of failing."""
import functools


@functools.lru_cache(maxsize=1)
def case_store_reachable() -> bool:
    try:
        from core.case_store import get_case_by_identifier
        rec = get_case_by_identifier("2023 SCMR 1977")
        return bool(rec and (rec.get("case_title") or rec.get("title")) not in (None, "", "2023 SCMR 1977"))
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def judgment_index_reachable() -> bool:
    try:
        from legal_ai.config import get_zilliz_client
        return get_zilliz_client() is not None
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def model_reachable() -> bool:
    try:
        from legal_ai.config import get_anthropic_client
        return get_anthropic_client() is not None
    except Exception:
        return False
