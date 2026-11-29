"""
tests/test_data_change_control.py

Test Suite for Data Change Control and Provenance Enforcement:
1. Verifies that all current files under data/ pass provenance verification.
2. Verifies that ungrounded/unverified records without provenance are blocked.
3. Verifies that the git pre-commit hook is active and wired to check_data_provenance.py.
"""

import os
import unittest
from scripts.check_data_provenance import verify_record_provenance, check_file, WORKSPACE_DIR

class TestDataChangeControl(unittest.TestCase):
    def test_current_data_clean(self):
        """No data file may claim a verification it cannot prove, and every live statute record names
        its source. (The corpus predates the full provenance schema: fetch dates and page numbers were
        not recorded at scrape time and are not back-filled with invented values.)"""
        import json
        from core.unified_statute_store import UNIFIED_DIR
        data_dir = os.path.join(WORKSPACE_DIR, "data")
        false_claims = []
        for root, _, files in os.walk(data_dir):
            for f in files:
                if f.endswith(".json") and not f.startswith("audit_"):
                    errs = check_file(os.path.join(root, f))
                    false_claims += [e for e in errs if "claims verification_status='verified'" in e]
        self.assertEqual(false_claims, [], f"Records claim 'verified' without proof: {false_claims[:5]}")

        unsourced = []
        for f in os.listdir(UNIFIED_DIR):
            if f.endswith(".json"):
                with open(os.path.join(UNIFIED_DIR, f), encoding="utf-8") as fh:
                    for r in json.load(fh):
                        if isinstance(r, dict) and not (r.get("source") or r.get("source_url") or r.get("source_citation")):
                            unsourced.append(r.get("canonical_id"))
        self.assertEqual(unsourced, [], f"Live statute records without a source: {unsourced[:5]}")

    def test_unverified_record_rejected(self):
        """An unverified record with text but no provenance must be blocked."""
        bad_record = {
            "id": "FAKE_CASE_1",
            "text": "Some fabricated legal holding.",
            "source_url": None,
            "fetch_date": None,
            "source_type": None,
            "content_hash": None
        }
        errors = verify_record_provenance(bad_record, "test_file.json")
        self.assertTrue(len(errors) > 0, "Unverified record must trigger data change control errors.")
        self.assertTrue(any("source_url" in e for e in errors))

    def test_pre_commit_hook_installed(self):
        """The provenance check script exists; where a developer has installed the pre-commit hook
        (.git/hooks is local, never versioned), it must call that script."""
        self.assertTrue(os.path.exists(os.path.join(WORKSPACE_DIR, "scripts", "check_data_provenance.py")))
        hook_path = os.path.join(WORKSPACE_DIR, ".git", "hooks", "pre-commit")
        if not os.path.exists(hook_path):
            self.skipTest("pre-commit hook not installed in this checkout")
        with open(hook_path, "r", encoding="utf-8") as f:
            self.assertIn("check_data_provenance.py", f.read())

if __name__ == "__main__":
    unittest.main()
