"""Testy odbior_auto.py: polecenia bramki przy plikach zakazanych (bramka.przy_zakazanych),
jedno powtorzenie oblanego polecenia (bramka.powtorz_oblane), licznik w uzycie.py i blokada bramki
na symulowanym zegarze.

Wszystko na tymczasowych repozytoriach git (atrapy jak w test_auto.py), bez sieci i bez wywolan kolejki.
"""
import json
import os
import sys
import tempfile
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import odbior_auto  # noqa: E402
import test_auto  # noqa: E402
import uzycie  # noqa: E402
import wiadra  # noqa: E402

SKRYPT = "scripts/deploy-x.ps1"           # nazwa z "deploy" = plik zakazany (jest_zakazany)
TEST_WDROZENIA = "jobs/_shared/test_deploy_x.py"
KOMUNIKAT_WSL = "WSL (12) ERROR: CreateProcessCommon:800: execvpe(/bin/bash) failed: No such file or directory"


def polecenie_py(kod):
    return [sys.executable, "-c", kod]


class BazaBramki(test_auto.BazaAuto):
    def setUp(self):
        super().setUp()
        # bez prawdziwego PowerShell takze przy biegu samego tego pliku (straznik korzenia nie jest wtedy importowany)
        czytnik = mock.patch.object(wiadra, "CZYTNIK_TEMPERATURY",
                                    lambda: {"temp_c": 50.0, "dlawienie": False, "cpu_proc": 5, "strefa": "atrapa"})
        czytnik.start()
        self.addCleanup(czytnik.stop)
        self.znaczniki = self.tmp / "znaczniki"
        self.znaczniki.mkdir()
        self.dodaj_odebrane(3)
        self.id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(self.id_, dozwolone=("web/...", "scripts/...", "jobs/..."))

    def znacznik(self, nazwa):
        return self.znaczniki / nazwa

    def licznik_cmd(self, nazwa, kody, extra=""):
        """Polecenie, ktore dopisuje przebieg do znacznika i konczy sie kodem kody[nr_przebiegu] (ostatni dalej)."""
        plik = self.znacznik(nazwa)
        return polecenie_py(
            "import pathlib, sys\n"
            f"p = pathlib.Path({str(plik)!r})\n"
            "n = len(p.read_text()) if p.exists() else 0\n"
            "p.write_text('x' * (n + 1))\n"
            f"print('PRZEBIEG', n + 1)\n{extra}"
            f"k = {list(kody)!r}\n"
            "sys.exit(k[min(n, len(k) - 1)])\n"
        )

    def przebiegi(self, nazwa):
        p = self.znacznik(nazwa)
        return len(p.read_text()) if p.exists() else 0

    def ustaw_bramke(self, polecenia, przy_zakazanych=None, **inne):
        b = self.cfg["pasy"][self.AGENT]["bramka"]
        b["polecenia"] = polecenia
        if przy_zakazanych is not None:
            b["przy_zakazanych"] = przy_zakazanych
        b.update(inne)
        self.zapisz_cfg()


class TestPrzyZakazanych(BazaBramki):
    def setUp(self):
        super().setUp()
        self.zwykla = self.licznik_cmd("zwykla", [0])

    def zak(self, kody=(0,), gdy_tylko=("scripts/*", "jobs/_shared/*")):
        # polecenie sprawdza tez, ze patch jest nalozony w kopii bramki
        cmd = self.licznik_cmd("zakazane", kody,
                               extra=f"import os\nprint('SKRYPT_JEST', os.path.isfile({SKRYPT!r}))\n")
        return {"gdy_tylko": list(gdy_tylko), "polecenia": [{"polecenie": cmd, "katalog": "."}]}

    def test_tylko_skrypt_wdrozenia_testy_zielone(self):
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak((0,)))
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)

        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "wstrzymana")
        self.assertEqual(a["powod"], "pliki_zakazane_testy_zielone")
        self.assertEqual(a["testy_przy_zakazanych"], "zielone")
        self.assertEqual(Path(a["testy_przy_zakazanych_log"]), folder / "bramka.log")
        self.assertEqual(a["poziom"], "C")
        self.assertEqual(a["powody"], [f"pliki_zakazane:{SKRYPT}"])
        self.assertIsNone(a["galaz"])
        self.assertEqual(a["patch"]["zakazane"], [SKRYPT])
        self.assertEqual(self.przebiegi("zakazane"), 1)
        self.assertEqual(self.przebiegi("zwykla"), 0)            # zwyklych polecen bramka nie uruchamia
        self.assertEqual(len(a["polecenia"]), 1)
        self.assertIn("SKRYPT_JEST True", (folder / "bramka.log").read_text(encoding="utf-8"))
        szkic = (folder / "ODBIOR_szkic.md").read_text(encoding="utf-8").splitlines()
        self.assertIn("testy_przy_zakazanych: zielone (bramka.log)", szkic)
        self.assertEqual(len(szkic), 7)
        self.assertEqual(test_auto.git("branch", "--list", "gemini-*", cwd=self.zrodlo), "")

    def test_tylko_skrypt_wdrozenia_testy_czerwone(self):
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak((1,)), powtorz_oblane=0)
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "wstrzymana")
        self.assertEqual(a["powod"], "pliki_zakazane_testy_czerwone")
        self.assertEqual(a["testy_przy_zakazanych"], "czerwone")
        self.assertEqual(a["poziom"], "C")
        self.assertEqual(self.przebiegi("zakazane"), 1)
        self.assertEqual(self.przebiegi("zwykla"), 0)
        self.assertIn("testy_przy_zakazanych: czerwone (bramka.log)",
                      (folder / "ODBIOR_szkic.md").read_text(encoding="utf-8"))

    def test_testy_przy_zakazanych_tez_maja_powtorzenie(self):
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak((1, 0)))
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["testy_przy_zakazanych"], "zielone")
        self.assertEqual(a["poziom"], "C")
        self.assertEqual(len(a["powtorzone"]), 1)
        self.assertEqual(self.przebiegi("zakazane"), 2)

    def test_skrypt_i_test_wdrozenia_pasuja_do_obu_wzorcow(self):
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak((0,)))
        patch = self.zrob_patch({SKRYPT: "Write-Host 1\n", TEST_WDROZENIA: "X = 1\n"})
        folder = self.utworz_wynik(self.id_, patch=patch)
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["patch"]["zakazane"], [TEST_WDROZENIA, SKRYPT])
        self.assertEqual(a["testy_przy_zakazanych"], "zielone")
        self.assertEqual(self.przebiegi("zakazane"), 1)

    def test_skrypt_i_package_json_nic_nie_rusza(self):
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak((0,)))
        patch = self.zrob_patch({SKRYPT: "Write-Host 1\n", "package.json": "{}\n"})
        folder = self.utworz_wynik(self.id_, patch=patch)
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "wstrzymana")
        self.assertEqual(a["powod"], "pliki_zakazane")
        self.assertEqual(a["poziom"], "C")
        self.assertEqual(a["polecenia"], [])
        self.assertNotIn("testy_przy_zakazanych", a)
        self.assertEqual(self.przebiegi("zakazane"), 0)
        self.assertEqual(self.przebiegi("zwykla"), 0)
        self.assertEqual(len((folder / "ODBIOR_szkic.md").read_text(encoding="utf-8").splitlines()), 6)

    def test_pas_bez_klucza_jak_dzis(self):
        self.ustaw_bramke([self.zwykla])
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"], a["poziom"]), ("wstrzymana", "pliki_zakazane", "C"))
        self.assertEqual(a["polecenia"], [])
        self.assertNotIn("testy_przy_zakazanych", a)
        self.assertEqual(self.przebiegi("zwykla"), 0)

    def test_patch_nie_wchodzi_to_blad_testow_i_poziom_c(self):
        test_auto.zapisz(self.zrodlo / SKRYPT, "Write-Host 0\n")
        hash2 = test_auto.commit(self.zrodlo, "skrypt")
        patch = self.zrob_patch({SKRYPT: "Write-Host 1\n"}, baza=hash2)   # na bazie hash1 skryptu nie ma
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak((0,)))
        folder = self.utworz_wynik(self.id_, patch=patch)
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "wstrzymana")
        self.assertEqual(a["powod"], "pliki_zakazane_testy_blad")
        self.assertEqual(a["testy_przy_zakazanych"], "blad")
        self.assertEqual(a["poziom"], "C")
        self.assertEqual(self.przebiegi("zakazane"), 0)
        self.assertIn("git apply", (folder / "bramka.log").read_text(encoding="utf-8"))

    def test_zly_ksztalt_klucza_jak_bez_klucza(self):
        self.ustaw_bramke([self.zwykla], przy_zakazanych={"gdy_tylko": "scripts/*", "polecenia": []})
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"]), ("wstrzymana", "pliki_zakazane"))

    def test_dopasowanie_wzorcow(self):
        wz = ["scripts/*", "jobs/_shared/*"]
        self.assertTrue(odbior_auto.wszystkie_pasuja(["scripts/a.ps1", "jobs/_shared/test_deploy_a.py"], wz))
        self.assertTrue(odbior_auto.wszystkie_pasuja(["scripts/sub/deploy.ps1"], wz))
        self.assertFalse(odbior_auto.wszystkie_pasuja(["scripts/a.ps1", "package.json"], wz))
        self.assertFalse(odbior_auto.wszystkie_pasuja(["web/scripts/deploy.ps1"], wz))
        self.assertFalse(odbior_auto.wszystkie_pasuja([], wz))

    def test_pasy_example_ma_klucz_przy_zakazanych(self):
        przyklad = json.loads((KOD / "pasy.example.json").read_text(encoding="utf-8-sig"))
        bramka = przyklad["pasy"]["agent_0001"]["bramka"]
        pz = odbior_auto.konfiguracja_przy_zakazanych(bramka)
        self.assertIsNotNone(pz)
        self.assertEqual(pz["gdy_tylko"], ["scripts/*"])
        cmd = pz["polecenia"][0]["polecenie"]
        self.assertEqual(cmd[0], bramka["polecenia"][1]["polecenie"][0])   # ten sam interpreter co testy Pythona
        self.assertIn("test_scripts_*.py", cmd)


class TestPowtorzOblane(BazaBramki):
    def wynik_web(self):
        return self.utworz_wynik(self.id_, patch=self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"}))

    def test_czerwone_potem_zielone_daje_zielona(self):
        cmd = self.licznik_cmd("flaky", [1, 0])
        self.ustaw_bramke([cmd])
        folder = self.wynik_web()
        with mock.patch.object(odbior_auto, "czekaj_na_chlodzenie_przed_powtorzeniem") as chlodzenie:
            self.assertEqual(self.uruchom_auto(), 0)
        chlodzenie.assert_called_once_with(str(self.korzen))
        self.sprawdz_czysto(self.id_, folder)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "zielona")
        self.assertEqual(a["powtorzone"], [" ".join(cmd)])
        self.assertEqual(a["polecenia"][0]["proby"], 2)
        self.assertEqual(a["polecenia"][0]["kod"], 0)
        self.assertEqual(a["galaz"], f"gemini-{self.id_}")
        log = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertIn("PRZEBIEG 1", log)
        self.assertIn("PRZEBIEG 2", log)
        self.assertIn("powtorzenie 1/1", log)
        self.assertIn("koniec: kod=1", log)
        self.assertIn("koniec: kod=0", log)

    def test_dwa_razy_czerwone_daje_czerwona(self):
        cmd = self.licznik_cmd("zawsze", [1])
        self.ustaw_bramke([cmd])
        folder = self.wynik_web()
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"], a["poziom"]), ("czerwona", "polecenie_kod_1", "zwrot"))
        self.assertEqual(self.przebiegi("zawsze"), 2)
        self.assertEqual(a["polecenia"][0]["proby"], 2)
        log = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertIn("PRZEBIEG 1", log)
        self.assertIn("PRZEBIEG 2", log)

    def test_powtorz_oblane_zero_bez_powtorzenia(self):
        cmd = self.licznik_cmd("zero", [1, 0])
        self.ustaw_bramke([cmd], powtorz_oblane=0)
        folder = self.wynik_web()
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "czerwona")
        self.assertEqual(self.przebiegi("zero"), 1)
        self.assertNotIn("powtorzone", a)
        self.assertNotIn("proby", a["polecenia"][0])

    def test_awaria_srodowiska_bez_powtorzenia(self):
        cmd = self.licznik_cmd("wsl", [1, 0], extra=f"print({KOMUNIKAT_WSL!r})\n")
        self.ustaw_bramke([cmd])
        folder = self.wynik_web()
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["powod"], odbior_auto.POWOD_SRODOWISKO)
        self.assertEqual(self.przebiegi("wsl"), 1)
        self.assertNotIn("powtorzone", a)

    def test_limit_czasu_bez_powtorzenia(self):
        cmd = self.licznik_cmd("timeout", [0], extra="import time\ntime.sleep(20)\n")
        self.ustaw_bramke([cmd], timeout_min=0.01)          # najmniej 1 s (max(1.0, ...))
        folder = self.wynik_web()
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"]), ("czerwona", "timeout_bramki"))
        self.assertEqual(self.przebiegi("timeout"), 1)
        self.assertNotIn("powtorzone", a)

    def test_czeka_30_s_i_bezpiecznik_przed_powtorzeniem(self):
        kopia = self.tmp / "kopia"
        kopia.mkdir()
        wynik = self.tmp / "wynik"
        wynik.mkdir()
        spania = []
        kolejnosc = []
        cfg = {"katalog": ".", "polecenia": [self.licznik_cmd("jednostkowy", [1, 0])], "timeout_min": 5}
        with mock.patch.object(odbior_auto, "CZEKAJ_PRZED_POWTORZENIEM_S", 30):
            status, powod, wyniki = odbior_auto.uruchom_polecenia_bramki(
                cfg, kopia, wynik, env=dict(os.environ),
                spij=lambda s: (spania.append(s), kolejnosc.append("spij")),
                przed_powtorzeniem=lambda: kolejnosc.append("bezpiecznik"))
        self.assertEqual((status, powod), ("zielona", "ok"))
        self.assertEqual(spania, [30])
        self.assertEqual(kolejnosc, ["spij", "bezpiecznik"])
        self.assertEqual(odbior_auto.powtorzone_polecenia(wyniki), [wyniki[0]["polecenie"]])

    def test_bezpiecznik_przed_powtorzeniem_czeka_na_spadek_temperatury(self):
        temperatury = [95.0, 80.0]
        zegar = [1_000_000.0]
        spania = []

        def spij(s):
            spania.append(s)
            zegar[0] += s

        def czytnik():
            t = temperatury.pop(0) if len(temperatury) > 1 else temperatury[0]
            return {"temp_c": t, "dlawienie": False, "cpu_proc": 10, "strefa": "atrapa"}

        with mock.patch.object(wiadra, "CZYTNIK_TEMPERATURY", czytnik):
            pomiar = odbior_auto.czekaj_na_chlodzenie_przed_powtorzeniem(self.korzen, spij=spij,
                                                                          zegar=lambda: zegar[0])
        self.assertEqual(spania, [30])
        self.assertEqual(pomiar["temp_c"], 80.0)
        self.assertIsNone(wiadra.bramka_czeka(self.korzen, zegar[0]))

    def test_liczba_powtorzen_z_konfiguracji(self):
        self.assertEqual(odbior_auto.liczba_powtorzen({}), 1)
        self.assertEqual(odbior_auto.liczba_powtorzen({"powtorz_oblane": 0}), 0)
        self.assertEqual(odbior_auto.liczba_powtorzen({"powtorz_oblane": 2}), 2)
        for zla in (-1, "1", True, 1.5, None):
            self.assertEqual(odbior_auto.liczba_powtorzen({"powtorz_oblane": zla}), 1)


class TestUzyciePowtorzone(unittest.TestCase):
    def test_uzycie_liczy_zielone_po_powtorzeniu(self):
        tmp = Path(tempfile.mkdtemp(prefix="uzycie_powt_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = tmp / "agent_0006" / "output"
        for nazwa, auto in (("ZAD-1_x", {"bramka": "zielona"}),
                            ("ZAD-2_x", {"bramka": "zielona", "powtorzone": ["npm run verify"]}),
                            ("ZAD-3_x", {"bramka": "czerwona", "powtorzone": ["npm run verify"]}),
                            ("ZAD-4_x", None)):
            (out / nazwa).mkdir(parents=True)
            if auto is not None:
                (out / nazwa / "AUTO.json").write_text(json.dumps(auto), encoding="utf-8")
        self.assertEqual(uzycie.bramki_zielone(sorted(out.iterdir())), (2, 1))
        raport = uzycie.podsumuj(tmp)
        self.assertIn("| Bramki zielone (po powtórzeniu) |", raport)
        self.assertIn("| 2 (1) |", raport)
        self.assertIn("Bramki zielone dopiero po powtórzeniu oblanego polecenia (niestabilne testy): 1", raport)


class TestBlokadaNaZegarze(unittest.TestCase):
    """Bramka czeka na miejsce lokalne i bezpiecznik (do 60 + 20 min) z bramka.lock; blokada nie moze wygasnac
    (90 min) ani w czasie czekania, ani w czasie samej bramki. Symulowany zegar, bez prawdziwego czekania."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="blokada_zegar_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.korzen = self.tmp / "korzen"
        self.blokada = self.korzen / "_logi" / "bramka.lock"
        self.zegar = [time.time()]
        self.logi = []

    def teraz(self):
        return self.zegar[0]

    def log(self, tekst, poziom="INFO"):
        self.logi.append(tekst)

    def inna_bramka_nie_wejdzie(self):
        """Druga bramka (inny proces) widzi swieza blokade i nie przejmuje jej."""
        self.assertTrue(odbior_auto.blokada_zajeta(self.blokada, zegar=self.teraz),
                        f"blokada wygasla po {int(self.teraz() - self.start) // 60} min")
        self.assertFalse(odbior_auto.zajmij_blokade(self.blokada, self.log, zegar=self.teraz))

    def test_blokada_nie_wygasa_przy_czekaniu_60_plus_20_min_i_dlugiej_bramce(self):
        self.start = self.teraz()
        self.assertTrue(odbior_auto.zajmij_blokade(self.blokada, self.log, zegar=self.teraz))

        def spij(s):
            self.zegar[0] += s
            self.inna_bramka_nie_wejdzie()

        def miejsce(korzen, cfg_wyk, kto, wypisz=None, spij=None, zegar=None, przy_czekaniu=None):
            for _ in range(120):                      # pelne 60 min czekania na miejsce lokalne
                przy_czekaniu()
                spij(30)
            return False

        def chlodzenie(korzen, cfg, kto, wypisz=None, spij=None, zegar=None, przy_czekaniu=None):
            for _ in range(40):                       # pelne 20 min bezpiecznika
                przy_czekaniu()
                spij(30)
            return {"temp_c": 93.0, "cpu_proc": 50}

        with mock.patch.object(wiadra, "wczytaj_cfg_wyk", lambda k: {}), \
                mock.patch.object(wiadra, "czekaj_na_miejsce_lokalne", miejsce), \
                mock.patch.object(wiadra, "czekaj_na_chlodzenie", chlodzenie):
            odbior_auto.czekaj_na_prace_lokalna(self.korzen, "agent_0006", self.blokada, self.log,
                                                spij=spij, zegar=self.teraz)
        self.assertEqual(int(self.teraz() - self.start), 80 * 60)

        # bramka po czekaniu: 2 wyniki po 60 min (timeout_min pasa), straznik odswieza co minute
        straznik = odbior_auto.StraznikBlokady(self.blokada, zegar=self.teraz)
        for _ in range(120):
            self.zegar[0] += 60
            self.assertTrue(straznik.odswiez())
            self.inna_bramka_nie_wejdzie()
        self.assertEqual(int(self.teraz() - self.start), 200 * 60)

        # kontrola: bez odswiezania blokada wygasa po 90 min i dopiero wtedy druga bramka ja przejmuje
        self.zegar[0] += 89 * 60
        self.inna_bramka_nie_wejdzie()
        self.zegar[0] += 2 * 60
        self.assertTrue(odbior_auto.zajmij_blokade(self.blokada, self.log, zegar=self.teraz))
        self.assertTrue(any("martwa blokada" in t for t in self.logi), self.logi)

    def test_odswiez_tylko_wlasna_blokade(self):
        self.blokada.parent.mkdir(parents=True)
        self.blokada.write_text("999999999", encoding="utf-8")
        stary = time.time() - 3600
        os.utime(self.blokada, (stary, stary))
        self.assertFalse(odbior_auto.odswiez_blokade(self.blokada, time.time()))
        self.assertAlmostEqual(self.blokada.stat().st_mtime, stary, delta=1)

    def test_watek_straznika_odswieza_blokade(self):
        self.assertTrue(odbior_auto.zajmij_blokade(self.blokada, self.log))
        stary = time.time() - 3600
        os.utime(self.blokada, (stary, stary))
        with odbior_auto.StraznikBlokady(self.blokada, co_s=0.05) as straznik:
            koniec = time.time() + 5
            while time.time() < koniec and self.blokada.stat().st_mtime < stary + 60:
                time.sleep(0.05)
        self.assertGreater(self.blokada.stat().st_mtime, stary + 60)
        self.assertFalse(straznik._watek.is_alive())


class TestStraznikWMain(BazaBramki):
    def test_main_odswieza_blokade_w_trakcie_bramki(self):
        blokada = self.korzen / "_logi" / "bramka.lock"
        obserwacje = {}

        def atrapa_polecen(bramka_cfg, kopia, wynik_dir):
            stary = time.time() - 3600
            os.utime(blokada, (stary, stary))
            koniec = time.time() + 5
            while time.time() < koniec and blokada.stat().st_mtime < stary + 60:
                time.sleep(0.05)
            obserwacje["odswiezona"] = blokada.stat().st_mtime > stary + 60
            return "zielona", "ok", []

        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"}))
        with mock.patch.object(odbior_auto, "ODSWIEZ_BLOKADE_CO_S", 0.05), \
                mock.patch.object(odbior_auto, "uruchom_polecenia_bramki", side_effect=atrapa_polecen):
            self.assertEqual(self.uruchom_auto(), 0)
        self.assertTrue(obserwacje["odswiezona"])
        self.assertEqual(self.wczytaj_auto(folder)["bramka"], "zielona")
        self.assertFalse(blokada.exists())


if __name__ == "__main__":
    unittest.main()
