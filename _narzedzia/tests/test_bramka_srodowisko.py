"""Testy odbior_auto.py: srodowisko polecen bramki (Git przed System32), rozpoznanie WSL i opcja --ponow.

Wszystko na tymczasowych repozytoriach git, bez sieci, z bramka udawana poleceniami Pythona.
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import odbior_auto  # noqa: E402
import test_auto  # noqa: E402

SYSTEM32 = r"C:\Windows\System32"
KOMUNIKAT_WSL = ("WSL (12) ERROR: CreateProcessCommon:800: execvpe(/bin/bash) failed: "
                 "No such file or directory")


class TestSrodowiskoBramki(test_auto.BazaAuto):
    def zrob_git(self):
        """Atrapa instalacji Git: <tmp>/Git z bin, usr/bin i cmd."""
        katalog = self.tmp / "Git"
        for pod in ("bin", "usr/bin", "cmd"):
            (katalog / pod).mkdir(parents=True)
        return katalog

    def sciezka_testowa(self):
        return os.pathsep.join([SYSTEM32, r"C:\Windows", r"C:\inne"])

    def test_katalogi_git_stoja_przed_system32(self):
        git_dir = self.zrob_git()
        logi = []
        with mock.patch.dict(os.environ, {"PATH": self.sciezka_testowa()}, clear=False):
            env = odbior_auto.srodowisko_bramki({"git_bash": str(git_dir)}, {}, lambda t, p="INFO": logi.append(t))
        elementy = env[odbior_auto._klucz_path(env)].split(os.pathsep)
        oczekiwane = [str(git_dir / "bin"), str(git_dir / "usr" / "bin"), str(git_dir / "cmd")]
        self.assertEqual(elementy[:3], oczekiwane)
        self.assertLess(elementy.index(oczekiwane[1]), elementy.index(SYSTEM32))
        self.assertEqual(logi, [])

    def test_klucz_git_bash_w_bramce_ma_pierwszenstwo_przed_globalnym(self):
        git_dir = self.zrob_git()
        inny = self.tmp / "Inny"
        (inny / "bin").mkdir(parents=True)
        self.assertEqual(odbior_auto.znajdz_katalog_git({"git_bash": str(inny)}, {"git_bash": str(git_dir)}), git_dir)

    def test_wykrycie_przez_git_z_path_i_brak_git(self):
        git_dir = self.zrob_git()
        git_exe = git_dir / "cmd" / "git.exe"
        git_exe.write_text("", encoding="utf-8")

        def fake_which(prog, *a, **k):
            return str(git_exe) if prog == "git" else None

        nie_ma = str(self.tmp / "brak_git")
        with mock.patch.object(odbior_auto, "DOMYSLNY_KATALOG_GIT", nie_ma):
            with mock.patch.object(odbior_auto.shutil, "which", fake_which):
                self.assertEqual(odbior_auto.znajdz_katalog_git({}, {}), git_dir.resolve())
            with mock.patch.object(odbior_auto.shutil, "which", lambda *a, **k: None):
                self.assertIsNone(odbior_auto.znajdz_katalog_git({}, {}))

    def test_brak_git_to_srodowisko_bez_zmian_i_ostrzezenie(self):
        # oczekiwane srodowisko trzeba zlapac wewnatrz `with`: po wyjsciu mock.patch.dict przywraca os.environ
        dziennik = self.tmp / "_logi" / "bramka.log"
        with mock.patch.dict(os.environ, {"PATH": self.sciezka_testowa()}, clear=False), \
                mock.patch.object(odbior_auto, "znajdz_katalog_git", lambda *a: None):
            oczekiwane = dict(os.environ)
            env = odbior_auto.srodowisko_bramki({}, {}, odbior_auto.Dziennik(dziennik))
        self.assertEqual(env, oczekiwane)
        self.assertEqual(env["PATH"], self.sciezka_testowa())
        linie = dziennik.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(linie), 1)
        self.assertIn("[WARN] nie znaleziono Git", linie[0])

    def test_brak_git_w_bramce_daje_jedno_ostrzezenie_w_logu(self):
        self.dodaj_odebrane(3)
        id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        folder = self.utworz_wynik(id_, patch=self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"}))
        with mock.patch.object(odbior_auto, "znajdz_katalog_git", lambda *a: None):
            self.assertEqual(self.uruchom_auto(), 0)
        self.assertEqual(self.wczytaj_auto(folder)["bramka"], "zielona")
        tekst = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertTrue(tekst.startswith("=== srodowisko ===\nnode: "))
        self.assertEqual([l for l in tekst.splitlines() if "[WARN]" in l],
                         [l for l in tekst.splitlines() if "nie znaleziono Git" in l])
        self.assertEqual(tekst.count("nie znaleziono Git"), 1)

    def test_atrapa_ze_stara_sygnatura_dalej_dziala(self):
        # test_izolacja i test_pauza podmieniaja uruchom_polecenia_bramki funkcja (bramka_cfg, kopia, wynik_dir)
        self.dodaj_odebrane(3)
        id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        folder = self.utworz_wynik(id_, patch=self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"}))
        oryg = odbior_auto.uruchom_polecenia_bramki
        with mock.patch.object(odbior_auto, "uruchom_polecenia_bramki",
                               side_effect=lambda bramka_cfg, kopia, wynik_dir: oryg(bramka_cfg, kopia, wynik_dir)):
            self.assertEqual(self.uruchom_auto(), 0)
        self.assertEqual(self.wczytaj_auto(folder)["bramka"], "zielona")

    def test_polecenie_bramki_dostaje_path_z_git_i_log_ma_naglowek(self):
        git_dir = self.zrob_git()
        self.dodaj_odebrane(3)
        self.cfg["git_bash"] = str(git_dir)
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", "import os; print('PIERWSZY=' + os.environ['PATH'].split(os.pathsep)[0])"],
        ]
        self.zapisz_cfg()
        id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        self.assertEqual(self.uruchom_auto(), 0)
        self.assertEqual(self.wczytaj_auto(folder)["bramka"], "zielona")
        tekst = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertIn(f"PIERWSZY={git_dir / 'bin'}", tekst)
        self.assertTrue(tekst.startswith("=== srodowisko ===\nnode: "))
        self.assertIn("\nbash: ", tekst)

    def test_wyjscie_wsl_daje_powod_srodowisko(self):
        self.dodaj_odebrane(3)
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", f"import sys; print({KOMUNIKAT_WSL!r}); sys.exit(1)"],
        ]
        self.zapisz_cfg()
        id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        self.assertEqual(self.uruchom_auto(), 0)
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "czerwona")
        self.assertEqual(auto["powod"], "srodowisko: bash wskazuje na WSL")
        self.assertIsNone(auto["galaz"])
        self.sprawdz_czysto(id_, folder)

    def test_zwykla_czerwona_bramka_nie_jest_srodowiskiem(self):
        self.assertFalse(odbior_auto.wyjscie_z_wsl("FAIL test_x\nAssertionError\n"))
        self.assertTrue(odbior_auto.wyjscie_z_wsl("krok 1\n" + KOMUNIKAT_WSL + "\n"))
        self.assertTrue(odbior_auto.wyjscie_z_wsl("WSL (5) ERROR: cos\n"))
        # "WSL (" daleko za poczatkiem wyjscia nie wystarcza
        self.assertFalse(odbior_auto.wyjscie_z_wsl("x\n" * 30 + "WSL (5) ERROR: cos\n"))


class TestPonowBramki(test_auto.BazaAuto):
    def przygotuj(self, status="ok", id_=None):
        self.dodaj_odebrane(3)
        id_ = id_ or test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        return id_, self.utworz_wynik(id_, patch=patch, status=status)

    def test_bez_ponow_istniejacy_auto_nie_jest_ruszany(self):
        _id, folder = self.przygotuj()
        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        przed = (folder / "AUTO.json").read_bytes()
        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        self.assertEqual((folder / "AUTO.json").read_bytes(), przed)
        self.assertFalse((folder / "_poprzednie").exists())

    def test_ponow_przenosi_stare_pliki_i_daje_nowy_wynik(self):
        id_, folder = self.przygotuj()
        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        stary = self.wczytaj_auto(folder)
        self.assertEqual(stary["bramka"], "zielona")
        stary_log = (folder / "bramka.log").read_text(encoding="utf-8")

        # po naprawie srodowiska ta sama paczka ma wyjsc czerwona z innego powodu: widac nowy wynik
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", "import sys; print('NOWY_BLAD'); sys.exit(3)"],
        ]
        self.zapisz_cfg()
        git_branch_przed = test_auto.git("branch", "--list", cwd=self.zrodlo)
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow"), 0)

        nowy = self.wczytaj_auto(folder)
        self.assertEqual(nowy["bramka"], "czerwona")
        self.assertEqual(nowy["powod"], "polecenie_kod_3")
        poprzednie = list((folder / "_poprzednie").iterdir())
        self.assertEqual(len(poprzednie), 1)
        self.assertEqual(json.loads((poprzednie[0] / "AUTO.json").read_text(encoding="utf-8")), stary)
        self.assertEqual((poprzednie[0] / "bramka.log").read_text(encoding="utf-8"), stary_log)
        self.assertIn("NOWY_BLAD", (folder / "bramka.log").read_text(encoding="utf-8"))
        self.assertEqual(test_auto.git("branch", "--list", cwd=self.zrodlo), git_branch_przed)
        self.sprawdz_czysto(id_, folder)

        # drugie ponowienie nie nadpisuje pierwszego archiwum
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow"), 0)
        self.assertEqual(len(list((folder / "_poprzednie").iterdir())), 2)

    def test_ponow_dla_czesciowo_z_patchem_dostaje_bramke(self):
        id_, folder = self.przygotuj(status="czesciowo")
        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"]), ("nie_dotyczy", "status_czesciowo"))

        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow"), 0)
        nowy = self.wczytaj_auto(folder)
        self.assertEqual(nowy["bramka"], "zielona")
        self.assertTrue((folder / "_poprzednie").is_dir())
        self.sprawdz_czysto(id_, folder)

    def test_ponow_czesciowo_bez_patcha_to_nie_dotyczy(self):
        self.paczka_md("ZAD-910", dozwolone=("web/...",))
        folder = self.utworz_wynik("ZAD-910", patch=None, status="czesciowo")
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow"), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"]), ("nie_dotyczy", "brak_patcha"))

    def test_ponow_bez_wynik_to_blad_uzycia(self):
        self.assertEqual(self.uruchom_auto("--ponow"), 2)

    def test_ponow_dziala_gdy_prace_id_nie_istnieje(self):
        # kopia bramki idzie z bazy i patcha, folder prace\<ID> nie jest potrzebny
        id_, folder = self.przygotuj()
        self.assertFalse((self.pas_dir / "prace" / id_).exists())
        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow"), 0)
        self.assertEqual(self.wczytaj_auto(folder)["bramka"], "zielona")


class TestBazaBramki(test_auto.BazaAuto):
    """--ponow --baza <hash>: bramka na nowszym commicie zrodla zamiast na bazie wyniku."""

    def setUp(self):
        super().setUp()
        # na hash1 bramka jest czerwona z powodu niezwiazanego z paczka (helper.H), poprawka w hash2
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", "import app, helper; assert app.wartosc() == 2; assert helper.H == 2"],
        ]
        self.zapisz_cfg()
        self.dodaj_odebrane(3)

    def przygotuj(self, zmiana_w_hash2):
        test_auto.zapisz(self.zrodlo / "web" / "helper.py", "H = 2\n")
        for rel, tresc in zmiana_w_hash2.items():
            test_auto.zapisz(self.zrodlo / rel, tresc)
        self.hash2 = test_auto.commit(self.zrodlo, "poprawka helper")
        id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        folder = self.utworz_wynik(id_, patch=self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"}))
        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["baza"]), ("czerwona", self.hash1))
        return id_, folder

    def test_ponow_na_nowszej_bazie_daje_zielona_i_galaz_na_tej_bazie(self):
        id_, folder = self.przygotuj({})
        krotki = self.hash2[:10]
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow", "--baza", krotki), 0)

        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "zielona")
        self.assertEqual(a["baza"], self.hash1)
        self.assertEqual(a["baza_bramki"], self.hash2)
        self.assertNotIn("konflikty", a)
        self.assertEqual(a["galaz"], f"gemini-{id_}")
        self.assertEqual(test_auto.git("rev-parse", f"{a['galaz']}^", cwd=self.zrodlo), self.hash2)
        self.assertEqual(test_auto.git("show", "-s", "--format=%s", a["galaz"], cwd=self.zrodlo).split("baza ")[-1],
                         f"{self.hash2[:10]})")
        poprzedni = list((folder / "_poprzednie").iterdir())
        self.assertEqual(len(poprzedni), 1)
        self.assertEqual(json.loads((poprzedni[0] / "AUTO.json").read_text(encoding="utf-8"))["bramka"], "czerwona")
        self.sprawdz_czysto(id_, folder)

    def test_patch_nie_wchodzi_na_baze_to_blad_z_plikami(self):
        id_, folder = self.przygotuj({"web/app.py": "def wartosc():\n    return 5\n"})
        galezie_przed = test_auto.git("branch", "--list", cwd=self.zrodlo)
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow", "--baza", self.hash2), 0)

        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "blad")
        self.assertEqual(a["powod"], "patch_nie_wchodzi_na_baze:web/app.py")
        self.assertEqual(a["konflikty"], ["web/app.py"])
        self.assertEqual((a["baza"], a["baza_bramki"]), (self.hash1, self.hash2))
        self.assertEqual(a["poziom"], "zwrot")
        self.assertIsNone(a["galaz"])
        self.assertEqual(a["polecenia"], [])
        self.assertIn("git apply", (folder / "bramka.log").read_text(encoding="utf-8"))
        self.assertEqual(test_auto.git("branch", "--list", cwd=self.zrodlo), galezie_przed)
        self.sprawdz_czysto(id_, folder)

    def test_baza_bez_ponow_to_blad_uzycia(self):
        id_, folder = self.przygotuj({})
        przed = (folder / "AUTO.json").read_bytes()
        self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--baza", self.hash2), 2)
        self.assertEqual(self.uruchom_auto("--baza", self.hash2), 2)
        self.assertEqual((folder / "AUTO.json").read_bytes(), przed)
        self.assertFalse((folder / "_poprzednie").exists())

    def test_nieistniejacy_hash_to_czytelny_blad(self):
        id_, folder = self.przygotuj({})
        przed = (folder / "AUTO.json").read_bytes()
        komunikaty = []
        with mock.patch.object(odbior_auto, "wypisz", komunikaty.append):
            for zly in ("0123456789abcdef0123456789abcdef01234567", "nie-ma-takiej", "--all"):
                self.assertEqual(self.uruchom_auto("--wynik", folder.name, "--ponow", f"--baza={zly}"), 2)
        self.assertEqual(len(komunikaty), 3)
        self.assertIn("nie ma commita '0123456789abcdef0123456789abcdef01234567'", komunikaty[0])
        self.assertEqual((folder / "AUTO.json").read_bytes(), przed)
        self.assertFalse((folder / "_poprzednie").exists())


if __name__ == "__main__":
    unittest.main()
