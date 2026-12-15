import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from anchorline import risk

RULES = json.loads((Path(__file__).parent.parent / "anchorline" / "rules.json").read_text())
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
NEWS = {"symbols": ["ACME"], "url": "https://x", "created_at": NOW - timedelta(hours=2)}
GOOD = {"symbol": "ACME", "conviction": 0.8, "thesis": "Beat-and-raise quarter with guidance well above consensus.",
        "what_would_prove_wrong": "Stock fades below pre-news price."}


def ctx(**kw):
    c = {"market_open": True, "today": "2026-12-15", "now": NOW, "trust": 0.5, "tradable": True, "held": set(),
         "opened_today": 0, "price": 50.0, "equity": 100_000, "cash": 100_000}
    c.update(kw)
    return c


class Gate(unittest.TestCase):
    def test_good_trade_passes_under_cap(self):
        ok, checks, qty, _ = risk.gate(GOOD, NEWS, ctx(), RULES)
        self.assertTrue(ok, checks)
        self.assertLessEqual(qty * 50, 10_000)

    def test_hallucinated_symbol_rejected(self):
        ok, checks, *_ = risk.gate({**GOOD, "symbol": "ZZZZ"}, NEWS, ctx(), RULES)
        self.assertFalse(checks["3_news_provenance"][0])

    def test_stale_or_missing_news_rejected(self):
        self.assertFalse(risk.gate(GOOD, None, ctx(), RULES)[0])
        old = {**NEWS, "created_at": NOW - timedelta(hours=48)}
        self.assertFalse(risk.gate(GOOD, old, ctx(), RULES)[0])

    def test_cash_floor_never_breached(self):
        ok, checks, qty, _ = risk.gate(GOOD, NEWS, ctx(cash=6_000), RULES)
        self.assertTrue(qty * 50 * 1.01 <= 6_000 - 5_000)
        self.assertFalse(risk.gate(GOOD, NEWS, ctx(cash=5_000), RULES)[0])

    def test_bad_source_loses_trust(self):
        table = {"benzinga/analyst_rating": [0, 4]}
        t = risk.trust(table, "benzinga/analyst_rating")
        self.assertLess(t, 0.2)
        self.assertFalse(risk.gate(GOOD, NEWS, ctx(trust=t), RULES)[0])

    def test_thin_reason_rejected(self):
        self.assertFalse(risk.gate({**GOOD, "thesis": "looks hot"}, NEWS, ctx(), RULES)[0])


class EmailChanges(unittest.TestCase):
    def test_bounds_and_allowlist(self):
        new, applied, rejected = risk.apply_changes(RULES, [
            {"key": "max_position_pct", "value": "5"}, {"key": "max_hold_trading_days", "value": "10"},
            {"key": "paper_only", "value": "false"}, {"key": "blocked_symbols", "value": "tsla, nvda"}])
        self.assertEqual(new["max_position_pct"], 5)
        self.assertEqual(new["target_position_pct"], 5)  # target pulled down under the new cap
        self.assertIn("max_hold_trading_days", rejected)
        self.assertIn("paper_only", rejected)
        self.assertEqual(new["blocked_symbols"], ["NVDA", "TSLA"])


class Hold(unittest.TestCase):
    def test_trading_days(self):
        days = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"]
        self.assertEqual(risk.trading_days_held(days, "2026-12-14", "2026-12-16"), 3)


if __name__ == "__main__":
    unittest.main()
