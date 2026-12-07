"""Patch dotykajacy sciezek z `wyklucz` pasa jest traktowany jak plik zakazany."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import odbior_auto  # noqa: E402


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


class TestWykluczZakazane(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "src" / "assets" / "photos").mkdir(parents=True)
        (self.repo / "src" / "pages").mkdir(parents=True)
        (self.repo / "src" / "pages" / "index.astro").write_text("<h1>a</h1>\n", encoding="utf-8")
        (self.repo / "src" / "assets" / "photos" / "a.jpg").write_bytes(b"JPEGDATA")
        git(self.repo, "init", "-q")
        git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "baza")

    def tearDown(self):
        self.tmp.cleanup()

    def patch(self, zmiana):
        zmiana()
        git(self.repo, "add", "-A")
        r = subprocess.run(["git", "-C", str(self.repo), "diff", "--cached", "--binary"], check=True,
                           capture_output=True)
        git(self.repo, "reset", "-q", "--hard")
        git(self.repo, "clean", "-qfd")
        plik = Path(self.tmp.name) / "zmiany.patch"
        plik.write_bytes(r.stdout)
        return plik

    def test_zmiana_poza_wykluczeniem_nie_jest_zakazana(self):
        plik = self.patch(lambda: (self.repo / "src" / "pages" / "index.astro").write_text("<h1>b</h1>\n"))
        info = odbior_auto.analizuj_patch(plik, "", cwd=self.repo, wykluczone=["src/assets/photos/"])
        self.assertEqual(info["plikow"], 1)
        self.assertEqual(info["zakazane"], [])

    def test_nowy_plik_w_wykluczonym_folderze_jest_zakazany(self):
        plik = self.patch(lambda: (self.repo / "src" / "assets" / "photos" / "b.jpg").write_bytes(b"X"))
        info = odbior_auto.analizuj_patch(plik, "", cwd=self.repo, wykluczone=["src/assets/photos/"])
        self.assertEqual(info["zakazane"], ["src/assets/photos/b.jpg"])

    def test_zmiana_istniejacego_wykluczonego_pliku_jest_zakazana(self):
        plik = self.patch(lambda: (self.repo / "src" / "assets" / "photos" / "a.jpg").write_bytes(b"INNE"))
        info = odbior_auto.analizuj_patch(plik, "", cwd=self.repo, wykluczone=["src\\assets\\photos\\"])
        self.assertEqual(info["zakazane"], ["src/assets/photos/a.jpg"])

    def test_bez_wykluczen_jak_dotad(self):
        plik = self.patch(lambda: (self.repo / "src" / "assets" / "photos" / "b.jpg").write_bytes(b"X"))
        self.assertEqual(odbior_auto.analizuj_patch(plik, "", cwd=self.repo)["zakazane"], [])
        self.assertEqual(odbior_auto.analizuj_patch(plik, "", cwd=self.repo, wykluczone=[])["zakazane"], [])


if __name__ == "__main__":
    unittest.main()
