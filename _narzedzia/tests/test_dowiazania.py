"""Kopia bramki z dowiazaniem: sprzatanie nie rusza celu."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import odbior_auto  # noqa: E402


def git(*a):
    subprocess.run(["git", *a], check=True, capture_output=True)


class TestDowiazaniaBramki(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        b = Path(self.tmp.name)
        self.repo, self.cel, self.baza = b / "repo", b / "cel_produkcyjny", b / "_bramki"
        self.repo.mkdir()
        (self.repo / "a.txt").write_text("a")
        git("-C", str(self.repo), "init", "-q")
        git("-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git("-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b")
        self.cel.mkdir()
        (self.cel / "pakiet.js").write_text("wazne")
        self.baza.mkdir()
        self.kopia = self.baza / "ZAD-1"
        git("-C", str(self.repo), "worktree", "add", "--detach", str(self.kopia), "HEAD")
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.kopia / "node_modules"), str(self.cel)],
                           capture_output=True)
        if r.returncode != 0:
            self.skipTest("brak mozliwosci utworzenia junction w tym srodowisku")

    def test_sprzatanie_nie_rusza_celu_junction(self):
        logi = []
        odbior_auto.posprzataj_kopie(str(self.repo), self.kopia, self.baza, lambda m, *p: logi.append(m))
        self.assertTrue((self.cel / "pakiet.js").is_file(), logi)
        self.assertFalse(self.kopia.exists())
        self.assertTrue(any("zdjeto 1 dowiazan" in m for m in logi), logi)

    def test_zdejmij_dowiazania_zwraca_liczbe(self):
        self.assertEqual(odbior_auto.zdejmij_dowiazania(self.kopia), 1)
        self.assertTrue((self.cel / "pakiet.js").is_file())
        self.assertFalse(os.path.lexists(self.kopia / "node_modules"))


if __name__ == "__main__":
    unittest.main()
