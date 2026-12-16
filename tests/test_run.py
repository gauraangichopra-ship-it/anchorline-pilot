import unittest
from datetime import datetime, timezone

from anchorline import run


class LastCall(unittest.TestCase):
    def at(self, day, h, m):
        run.today, run.now = day, datetime(2026, 12, int(day[-2:]), h, m, tzinfo=timezone.utc)
        return run.last_call({"pilot_end": "2026-12-18"})

    def test_cutoff(self):
        self.assertFalse(self.at("2026-12-17", 20, 30))  # normal day: keep the 3-day rule
        self.assertFalse(self.at("2026-12-18", 19, 0))   # final day, still trading
        self.assertTrue(self.at("2026-12-18", 19, 15))   # 14:15 ET: stop buying, sell all
        self.assertTrue(self.at("2026-12-19", 1, 0))     # after the pilot


if __name__ == "__main__":
    unittest.main()
