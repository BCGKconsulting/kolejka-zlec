"""Rozpoznawanie limitu na prawdziwych komunikatach Antigravity."""
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import relay_antigravity as relay  # noqa: E402

MTIME = datetime(2026, 11, 27, 22, 0, 0).timestamp()


class TestKomunikatyLimitu(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def rozpoznaj(self, tekst, model="gemini-4-neon-high"):
        plik = Path(self.tmp.name) / "r.db"
        plik.write_bytes(b"\x00\x01naglowek\x00" + tekst.encode("utf-8") + b"\x00\x02")
        return relay.rozpoznaj_limit(plik, model=model, mtime=MTIME)

    def test_cli_tydzien_czas_go(self):
        w = self.rozpoznaj("RESOURCE_EXHAUSTED (code 429): Individual quota reached. Contact your administrator "
                           "to enable overages. Resets in 167h39m40s.")
        self.assertEqual(w["rodzaj"], "tydzien")
        self.assertEqual(w["reset"], "2026-12-04T21:39:40")

    def test_api_5h_czas_go(self):
        w = self.rozpoznaj("Cloud Code Assist API error (429): You have exhausted your capacity on this model. "
                           "Your quota will reset after 1h53m44s.", model="claude-sonnet-5-5-high")
        self.assertEqual((w["pula"], w["rodzaj"], w["reset"]), ("claude", "5h", "2026-11-27T23:53:44"))

    def test_baner_data_us(self):
        w = self.rozpoznaj("Model quota reached. Your plan\u2019s baseline quota will refresh on 11/28/2026, "
                           "2:29:42 AM. You can upgrade to the Google AI Ultra plan.")
        self.assertEqual((w["rodzaj"], w["reset"]), ("5h", "2026-11-28T02:29:42"))

    def test_baner_resume_at_pm(self):
        w = self.rozpoznaj("You have reached the quota limit for this model. You can resume using this model at "
                           "12/1/2026, 3:36:33 PM. You can upgrade to the Google AI Ultra plan.")
        self.assertEqual((w["rodzaj"], w["reset"]), ("tydzien", "2026-12-01T15:36:33"))

    def test_baseline_bez_czasu(self):
        w = self.rozpoznaj("Baseline model quota reached")
        self.assertEqual((w["rodzaj"], w["reset"]), ("nieznany", None))

    def test_tekst_o_limitach_bez_sygnatury_nie_jest_limitem(self):
        self.assertIsNone(self.rozpoznaj("Plan ma limit 5-godzinny i tygodniowy; quota, rate limit, 429."))


if __name__ == "__main__":
    unittest.main()
