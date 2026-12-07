"""Testy izolacji wykluczonych tresci: cache modulow i kopia bramki poza folderem pasa."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import eksport  # noqa: E402
import odbior_auto  # noqa: E402
import relay_antigravity as relay  # noqa: E402


def _chmod(func, sciezka, _exc):
    os.chmod(sciezka, stat.S_IWRITE)
    func(sciezka)


def git(*args, cwd):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def zapisz(sciezka, tekst="x\n"):
    sciezka = Path(sciezka)
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    sciezka.write_text(tekst, encoding="utf-8")


def commit(zrodlo, komunikat):
    git("add", "-A", cwd=zrodlo)
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", komunikat, cwd=zrodlo)
    return git("rev-parse", "HEAD", cwd=zrodlo)


class TestKopiujDrzewoPomin(unittest.TestCase):
    """kopiuj_drzewo z parametrem pomin pomija katalogi cache na kazdym poziomie."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="izolacja_kopia_"))
        self.addCleanup(shutil.rmtree, self.tmp, onexc=_chmod)
        self.src = self.tmp / "src" / "node_modules"
        zapisz(self.src / "astro" / "package.json", '{"version": "5.0.0"}\n')
        zapisz(self.src / "pakiet" / "index.js", "module.exports = 1\n")
        zapisz(self.src / ".astro" / "assets" / "dziecko.webp", "WEBP")
        zapisz(self.src / "pakiet" / ".cache" / "miniatura.jpg", "JPG")
        zapisz(self.src / "gleboko" / "pod" / ".vite" / "deps.js", "VITE")
        zapisz(self.src / ".next" / "cache" / "x.bin", "NEXT")
        zapisz(self.src / "inny" / ".parcel-cache" / "p.bin", "PARCEL")
        zapisz(self.src / ".turbo" / "t.json", "{}")

    def _sprawdz_wynik_bez_cache(self, dst):
        self.assertEqual((dst / "astro" / "package.json").read_text(encoding="utf-8"), '{"version": "5.0.0"}\n')
        self.assertEqual((dst / "pakiet" / "index.js").read_text(encoding="utf-8"), "module.exports = 1\n")
        for brak in (
            dst / ".astro",
            dst / "pakiet" / ".cache",
            dst / "gleboko" / "pod" / ".vite",
            dst / ".next",
            dst / "inny" / ".parcel-cache",
            dst / ".turbo",
        ):
            self.assertFalse(brak.exists(), f"nie powinien zostac skopiowany: {brak}")

    def test_kopiuj_drzewo_z_pomin_domyslna_sciezka(self):
        dst = self.tmp / "dst_robocopy"
        eksport.kopiuj_drzewo(self.src, dst, pomin=eksport.KATALOGI_CACHE)
        self._sprawdz_wynik_bez_cache(dst)

    def test_kopiuj_drzewo_z_pomin_galaz_copytree(self):
        dst = self.tmp / "dst_copytree"
        with mock.patch.object(eksport.shutil, "which", return_value=None):
            eksport.kopiuj_drzewo(self.src, dst, pomin=eksport.KATALOGI_CACHE)
        self._sprawdz_wynik_bez_cache(dst)

    def test_kopiuj_drzewo_czysci_istniejacy_cache_w_celu(self):
        dst = self.tmp / "dst_istniejacy"
        zapisz(dst / ".astro" / "assets" / "stare.webp", "STARE")
        zapisz(dst / "pakiet" / ".cache" / "stare.jpg", "STARE")
        eksport.kopiuj_drzewo(self.src, dst, pomin=eksport.KATALOGI_CACHE)
        self._sprawdz_wynik_bez_cache(dst)

    def test_kopiuj_drzewo_bez_pomin_kopiuje_wszystko(self):
        dst = self.tmp / "dst_pelny"
        eksport.kopiuj_drzewo(self.src, dst)
        self.assertTrue((dst / ".astro" / "assets" / "dziecko.webp").is_file())
        self.assertTrue((dst / "pakiet" / ".cache" / "miniatura.jpg").is_file())


class BazaIzolacji(unittest.TestCase):
    AGENT = "agent_0021"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="izolacja_repo_"))
        self.addCleanup(shutil.rmtree, self.tmp, onexc=_chmod)

        self.zrodlo = self.tmp / "zrodlo"
        self.zrodlo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.zrodlo)
        git("config", "user.name", "test", cwd=self.zrodlo)
        git("config", "user.email", "test@localhost", cwd=self.zrodlo)
        git("config", "core.autocrlf", "false", cwd=self.zrodlo)

        lock = {
            "name": "strona",
            "lockfileVersion": 3,
            "packages": {
                "": {
                    "dependencies": {"astro": "^5.0.0"},
                    "devDependencies": {"pakiet": "^1.0.0"},
                },
                "node_modules/astro": {"version": "5.0.0"},
                "node_modules/pakiet": {"version": "1.2.3"},
            },
        }
        zapisz(self.zrodlo / ".gitignore", "node_modules/\n")
        zapisz(self.zrodlo / "package-lock.json", json.dumps(lock, indent=2) + "\n")
        zapisz(self.zrodlo / "src" / "pages" / "index.astro", "<h1>start</h1>\n")
        zapisz(self.zrodlo / "src" / "assets" / "photos" / "dziecko.jpg", "PRYWATNE_ZDJECIE")
        self.hash1 = commit(self.zrodlo, "baza")

        # node_modules w zrodle z cache Astro i zagniezdzonym .cache
        nm = self.zrodlo / "node_modules"
        zapisz(nm / "astro" / "package.json", '{"version": "5.0.0"}\n')
        zapisz(nm / "pakiet" / "package.json", '{"version": "1.2.3"}\n')
        zapisz(nm / ".astro" / "assets" / "dziecko.webp", "PRYWATNA_KOPIA_WEBP")
        zapisz(nm / "pakiet" / ".cache" / "obraz.avif", "PRYWATNA_KOPIA_AVIF")

        self.korzen = self.tmp / "korzen"
        self.pas_dir = self.korzen / self.AGENT
        (self.pas_dir / "input").mkdir(parents=True)
        (self.pas_dir / "output").mkdir(parents=True)

        self.pas_cfg = {
            "zrodlo": str(self.zrodlo),
            "galaz": "main",
            "wyklucz": ["src/assets/photos/"],
            "moduly": ["node_modules"],
            "bramka": {
                "katalog": ".",
                "polecenia": [],
                "timeout_min": 5,
                "galaz_po_zielonej": True,
                "limit_linii": 400,
                "limit_plikow": 15,
            },
        }
        self.cfg = {
            "korzen": str(self.korzen),
            "pasy": {self.AGENT: self.pas_cfg},
        }
        self.cfg_plik = self.korzen / "_narzedzia" / "pasy.json"
        zapisz(self.cfg_plik, json.dumps(self.cfg, indent=2))


class TestIzolacjaModulow(BazaIzolacji):
    """Kopia modulow do migawki repo\\ i do prace\\<ID>\\repo pomija KATALOGI_CACHE."""

    def test_eksport_migawka_pomija_cache_i_zgodnosc_dziala(self):
        self.assertEqual(eksport.eksportuj(self.cfg, self.AGENT), (0, "wyeksportowano"))
        repo = self.pas_dir / "repo"
        nm = repo / "node_modules"

        self.assertFalse((repo / "src" / "assets" / "photos").exists())
        self.assertFalse((nm / ".astro").exists())
        self.assertFalse((nm / "pakiet" / ".cache").exists())
        self.assertTrue((nm / "astro" / "package.json").is_file())
        self.assertTrue((nm / "pakiet" / "package.json").is_file())
        self.assertTrue(eksport.moduly_zgodne(nm, repo / "package-lock.json"))
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")

        # ponowny eksport widzi zgodna kopie i nie przywraca cache
        self.assertEqual(eksport.eksportuj(self.cfg, self.AGENT), (0, "aktualna"))
        self.assertFalse((nm / ".astro").exists())

    def test_relay_kopia_robocza_pomija_astro_i_cache(self):
        op = {
            "model": "gemini-4-neon-high",
            "typ": "kod",
            "baza": self.hash1,
            "porownaj": None,
            "baza_z": "czubek main",
            "repo": True,
            "siec": False,
        }
        with mock.patch.object(relay, "KORZEN", self.korzen):
            dane = relay.zbuduj_kopie(self.AGENT, self.pas_dir, self.pas_cfg, "ZAD-901", op)

        self.assertIsNotNone(dane)
        self.assertTrue(dane["testy_dostepne"])
        self.assertEqual(dane["moduly"], {"node_modules": "skopiowano"})

        repo = self.pas_dir / "prace" / "ZAD-901" / "repo"
        nm = repo / "node_modules"
        self.assertFalse((repo / "src" / "assets" / "photos").exists())
        self.assertFalse((nm / ".astro").exists())
        self.assertFalse((nm / "pakiet" / ".cache").exists())
        self.assertTrue((nm / "astro" / "package.json").is_file())
        self.assertTrue((nm / "pakiet" / "package.json").is_file())
        self.assertTrue(eksport.moduly_zgodne(nm, repo / "package-lock.json"))
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")

    def test_stary_znacznik_bez_pomin_czysci_wyciek_cache(self):
        self.assertEqual(eksport.eksportuj(self.cfg, self.AGENT), (0, "wyeksportowano"))
        repo = self.pas_dir / "repo"
        nm = repo / "node_modules"
        sha = eksport.sha_pliku(repo / "package-lock.json")
        # symulacja starej kopii sprzed poprawki (bez klucza "pomin" i z wyciekiem .astro)
        zapisz(nm / ".astro" / "assets" / "stare.webp", "WYCIEK")
        eksport.zapisz_json(nm / eksport.ZNACZNIK_MODULOW, {"lock_sha": sha, "z": str(self.zrodlo / "node_modules")})

        stany = eksport.zapewnij_moduly(self.pas_cfg, self.pas_dir, lambda *_a, **_k: None, self.AGENT)
        self.assertEqual(stany, {"node_modules": "skopiowano"})
        self.assertFalse((nm / ".astro").exists())
        znak = json.loads((nm / eksport.ZNACZNIK_MODULOW).read_text(encoding="utf-8"))
        self.assertEqual(znak["pomin"], eksport.KATALOGI_CACHE)


class TestIzolacjaBramki(BazaIzolacji):
    """odbior_auto zaklada kopie bramki w <korzen>/_bramki/<pas>/<ID> i sprzata po biegu."""

    def _zrob_patch(self):
        rob = self.tmp / "patch_rob"
        eksport.zbuduj_migawke(self.zrodlo, self.hash1, rob, self.pas_cfg["wyklucz"], self.tmp)
        try:
            zapisz(rob / "src" / "pages" / "index.astro", "<h1>zmiana</h1>\n")
            git("add", "-A", cwd=rob)
            r = subprocess.run(
                ["git", "diff", "--cached", "--binary"],
                cwd=rob,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            return r.stdout
        finally:
            shutil.rmtree(rob, onexc=_chmod)

    def _utworz_wynik(self, id_, patch):
        zapisz(
            self.pas_dir / "input" / id_ / "PACZKA.md",
            f"# Paczka {id_}\n\n- **Typ:** kod\n\n## Zakres zmian\n- Wolno zmieniać:\n  - `src/pages/...`\n",
        )
        folder = self.pas_dir / "output" / f"{id_}_2026-11-27"
        zapisz(
            folder / "DONE.json",
            json.dumps({
                "id": id_,
                "status": "ok",
                "podsumowanie": "Zmiana strony",
                "model": "gemini-4-neon-high",
                "baza": self.hash1,
                "start": "2026-11-27T10:00:00+01:00",
                "koniec": "2026-11-27T10:01:00+01:00",
            }),
        )
        zapisz(folder / "zmiany.patch", patch)
        return folder

    def _uruchom_auto(self, *extra):
        return odbior_auto.main(["--config", str(self.cfg_plik), "--pas", self.AGENT, *extra])

    def _liczba_worktree(self):
        wt = git("worktree", "list", "--porcelain", cwd=self.zrodlo)
        return len([l for l in wt.splitlines() if l.startswith("worktree ")])

    def test_bramka_w_nowej_sciezce_poza_pasem_i_sprzatana_po_biegu(self):
        id_ = "ZAD-910"
        folder = self._utworz_wynik(id_, self._zrob_patch())
        oczekiwana_kopia = self.korzen / "_bramki" / self.AGENT / id_
        obserwacje = {}

        def atrapa_polecen(bramka_cfg, kopia, wynik_dir):
            kopia = Path(kopia)
            obserwacje["kopia"] = kopia
            obserwacje["istnieje_podczas"] = kopia.is_dir()
            obserwacje["stara_sciezka_istnieje"] = (self.pas_dir / "bramka").exists()
            obserwacje["ma_pelne_zdjecie"] = (kopia / "src" / "assets" / "photos" / "dziecko.jpg").is_file()
            obserwacje["ma_pakiet"] = (kopia / "node_modules" / "pakiet" / "package.json").is_file()
            obserwacje["ma_astro_cache"] = (kopia / "node_modules" / ".astro").exists()
            return "zielona", "ok", []

        with mock.patch.object(odbior_auto, "uruchom_polecenia_bramki", side_effect=atrapa_polecen):
            self.assertEqual(self._uruchom_auto("--wynik", folder.name), 0)

        self.assertEqual(obserwacje["kopia"].resolve(), oczekiwana_kopia.resolve())
        self.assertTrue(obserwacje["istnieje_podczas"])
        self.assertFalse(obserwacje["stara_sciezka_istnieje"])
        self.assertTrue(obserwacje["ma_pelne_zdjecie"])
        self.assertTrue(obserwacje["ma_pakiet"])
        self.assertFalse(obserwacje["ma_astro_cache"])
        self.assertFalse(eksport.wewnatrz(oczekiwana_kopia, self.pas_dir))

        # po biegu kopia i worktree sa posprzatane, a w pasie nie ma folderu bramka
        self.assertFalse(oczekiwana_kopia.exists())
        self.assertFalse((self.pas_dir / "bramka").exists())
        self.assertEqual(self._liczba_worktree(), 1)
        auto = json.loads((folder / "AUTO.json").read_text(encoding="utf-8"))
        self.assertEqual(auto["bramka"], "zielona")

    def test_ponowne_uzycie_i_martwy_worktree_w_nowej_sciezce(self):
        patch = self._zrob_patch()

        # 1) pozostaly katalog worktree pod nowa sciezka -> sprzatniety i utworzony na nowo
        id1 = "ZAD-911"
        stara_nowa = self.korzen / "_bramki" / self.AGENT / id1
        stara_nowa.parent.mkdir(parents=True, exist_ok=True)
        git("worktree", "add", "--detach", str(stara_nowa), self.hash1, cwd=self.zrodlo)
        zapisz(stara_nowa / "smiec.txt", "do usuniecia\n")

        f1 = self._utworz_wynik(id1, patch)
        self.assertEqual(self._uruchom_auto("--wynik", f1.name), 0)
        self.assertEqual(json.loads((f1 / "AUTO.json").read_text(encoding="utf-8"))["bramka"], "zielona")
        self.assertFalse(stara_nowa.exists())
        self.assertEqual(self._liczba_worktree(), 1)

        # 2) martwy wpis worktree (folder skasowany recznie bez prune) -> prune i czysty bieg
        id2 = "ZAD-912"
        martwa = self.korzen / "_bramki" / self.AGENT / id2
        git("worktree", "add", "--detach", str(martwa), self.hash1, cwd=self.zrodlo)
        shutil.rmtree(martwa, onexc=_chmod)
        self.assertEqual(self._liczba_worktree(), 2)

        f2 = self._utworz_wynik(id2, patch)
        self.assertEqual(self._uruchom_auto("--wynik", f2.name), 0)
        self.assertEqual(json.loads((f2 / "AUTO.json").read_text(encoding="utf-8"))["bramka"], "zielona")
        self.assertFalse(martwa.exists())
        self.assertEqual(self._liczba_worktree(), 1)

    def test_sprzatanie_starych_kopii_w_pas_bramka(self):
        id_ = "ZAD-913"
        stara_id = self.pas_dir / "bramka" / id_
        stara_inna = self.pas_dir / "bramka" / "ZAD-STARY"
        stara_id.parent.mkdir(parents=True, exist_ok=True)
        git("worktree", "add", "--detach", str(stara_id), self.hash1, cwd=self.zrodlo)
        git("worktree", "add", "--detach", str(stara_inna), self.hash1, cwd=self.zrodlo)
        self.assertEqual(self._liczba_worktree(), 3)

        folder = self._utworz_wynik(id_, self._zrob_patch())
        self.assertEqual(self._uruchom_auto("--wynik", folder.name), 0)

        self.assertEqual(json.loads((folder / "AUTO.json").read_text(encoding="utf-8"))["bramka"], "zielona")
        self.assertFalse(stara_id.exists())
        self.assertFalse(stara_inna.exists())
        self.assertFalse((self.pas_dir / "bramka").exists())
        self.assertFalse((self.korzen / "_bramki" / self.AGENT / id_).exists())
        self.assertEqual(self._liczba_worktree(), 1)


if __name__ == "__main__":
    unittest.main()
