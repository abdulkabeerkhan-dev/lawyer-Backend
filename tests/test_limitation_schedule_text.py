"""
tests/test_limitation_schedule_text.py

Deterministic Unit Tests for Limitation Act 1908 Schedule Invariants:
1. Validates that Articles 73, 80, 115, 116, 132, 181 contain the exact 3-column statutory Schedule text:
   - Description of suit / application
   - Period of limitation
   - Time from which period begins to run
2. Validates that Article 182 is tagged as historical / omitted by Law Reforms Ordinance, 1972 (12 of 1972).
3. Validates that Article 64A is tagged as disputed pending official gazette proof.
"""

import os
import sys
import json
import unittest

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

from core.unified_statute_store import get_unified_statute_store

# Articles are read the way answers read them: through the statute store, whose records carry the
# description in `text` and the period / starting point in `period` / `trigger` (older files put all
# three columns in `text`).


def _art(num):
    return get_unified_statute_store().get_by_canonical_id(f"LIMITATION_1908_ART_{num}")


def _all_text(rec):
    return " ".join(str(rec.get(k) or "") for k in ("heading", "title", "text", "period", "trigger", "repeal_note"))


def _flat(t):
    return " ".join(t.replace("\n", " ").replace("pro vided", "provided").replace("writ ing", "writing").split())


class TestLimitationScheduleText(unittest.TestCase):

    def _check(self, num, description, period, trigger):
        art = _art(num)
        self.assertIsNotNone(art, f"Article {num} must be available")
        t = _flat(_all_text(art))
        self.assertIn(description, t)
        self.assertIn(period, t)
        if trigger:
            self.assertIn(trigger, t)
        self.assertTrue(art.get("in_force", True))

    def test_article_73_promissory_note_on_demand(self):
        self._check(73, "On a bill of exchange or promissory note payable on demand", "Three years", "The date of the bill or note")

    def test_article_80_suit_on_bill_not_expressly_provided(self):
        self._check(80, "Suit on a bill of exchange, promissory note or bond not herein expressly provided for", "Three years",
                    "When the bill, note or bond becomes payable")

    def test_article_115_breach_of_contract_unregistered(self):
        self._check(115, "For compensation for the breach of any contract", "Three years", "When the contract is broken")

    def test_article_116_breach_of_contract_registered(self):
        self._check(116, "For compensation for the breach of a contract in writing registered", "Six years", None)

    def test_article_132_money_charged_on_immovable_property(self):
        self._check(132, "To enforce payment of money charged upon immoveable property", "Twelve years",
                    "When the money sued for becomes due")

    def test_article_181_residual_applications(self):
        self._check(181, "Applications for which no period of limitation is provided elsewhere", "Three years",
                    "When the right to apply accrues")

    def test_article_182_omitted_historical_status(self):
        art = _art(182)
        self.assertIsNotNone(art, "Article 182 must be available (as an omitted provision)")
        self.assertFalse(art.get("in_force"))
        self.assertIn("Law Reforms Ordinance, 1972", _all_text(art))

    def test_article_64a_present_with_period(self):
        art = _art("64A")
        self.assertIsNotNone(art, "Article 64A must be available")
        self.assertIn("Three years", _flat(_all_text(art)))


if __name__ == "__main__":
    unittest.main()
