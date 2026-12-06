import unittest

from quota import agy_groups, claude_windows, codex_windows


class QuotaTests(unittest.TestCase):
    def test_codex_uses_actual_window_length_and_preserves_zero(self):
        limits = {"primary": {"usedPercent": 14, "windowDurationMins": 60},
                  "secondary": {"usedPercent": 0, "windowDurationMins": 10080, "resetsAt": 2000000000}}
        self.assertEqual(codex_windows(limits), {"10080": {"used": 0, "reset": 2000000000}})

    def test_agy_keeps_groups_and_omits_epoch_sentinel(self):
        group = {"name": "Gemini Models", "buckets": [
            {"window": "5h", "remaining_fraction": 0.375, "reset_time": "1970-01-01T00:00:00Z"},
            {"window": "weekly", "remaining_fraction": 0, "reset_time": "2030-01-01T00:00:00Z"},
        ]}
        self.assertEqual(agy_groups([group]), [{"name": "Gemini Models", "windows": {
            "300": {"used": 62.5, "reset": None}, "10080": {"used": 100, "reset": 1893456000},
        }}])

    def test_claude_does_not_infer_a_missing_window(self):
        self.assertEqual(claude_windows({}), {})
        fields = {"rate_limits": {"seven_day": {"used_percentage": 42.5, "resets_at": 2000000000}}}
        self.assertEqual(claude_windows(fields), {"10080": {"used": 42.5, "reset": 2000000000}})


if __name__ == "__main__":
    unittest.main()
