import unittest

import usage


class UsageReportTest(unittest.TestCase):
    def tracker(self):
        t = usage.UsageTracker()
        t.record("claude-sonnet-5-5", 1000, 200, "PDF/image transcription")
        t.record("claude-sonnet-5-5", 3000, 100, "PDF/image transcription")
        t.record("claude-haiku-5-5", 500, 10, "request authorization fallback")
        t.record_error("claude-haiku-5-5", "request authorization fallback")
        return t

    def test_totals_per_model_and_purpose(self):
        t = self.tracker()
        self.assertEqual((t.total_calls(), t.total_tokens()), (3, 4810))
        self.assertEqual(t.by_model["claude-sonnet-5-5"].calls, 2)
        self.assertEqual(t.by_purpose[("claude-haiku-5-5", "request authorization fallback")].errors, 1)

    def test_report_has_every_required_figure(self):
        text = usage.render_report(self.tracker(), 10, "python3 code/main.py")
        for needle in ("Anthropic", "claude-sonnet-5-5", "claude-haiku-5-5", "Model calls | 3", "Input tokens | 4500",
                       "Output tokens | 310", "Total tokens | 4810", "Average tokens per request | 481.0",
                       "Estimated total cost (USD)", "Estimated cost per request (USD)", "Pricing assumption"):
            self.assertIn(needle, text)
        expected = (4000 * 2 + 300 * 10 + 500 * 0.10 + 10 * 0.50) / 1_000_000
        self.assertIn(f"{expected:.4f}", text)
        self.assertNotIn("Not final", text)

    def test_cache_hits_mark_the_report_as_not_final(self):
        t = self.tracker()
        t.record_cache_hit("PDF/image transcription")
        self.assertIn("Not final", usage.render_report(t, 10, "cmd"))

    def test_unknown_model_cost_is_reported_as_unknown(self):
        t = usage.UsageTracker()
        t.record("some-new-model", 10, 10, "x")
        self.assertIn("unknown", usage.render_report(t, 1, "cmd"))


if __name__ == "__main__":
    unittest.main()
