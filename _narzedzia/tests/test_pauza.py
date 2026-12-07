"""Testy pauzy ciezkiej pracy kolejki: pauza.py, odbior_auto, relay, odbior, czekaj."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))

import czekaj  # noqa: E402
import eksport  # noqa: E402
import odbior  # noqa: E402
import odbior_auto  # noqa: E402
import pauza  # noqa: E402
import relay_antigravity as relay  # noqa: E402
from test_auto import BazaAuto, ID_BEZ_LOSU  # noqa: E402
from test_pas import BazaTestu, RelayTestu, commit, zapisz  # noqa: E402


class TestPauzaModul(unittest.TestCase):
    """pauza.py: start, przedluzenie, stop, stan, bledy wywolania i aktywna()."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pauza_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.korzen = self.tmp / "korzen"
        self.komunikaty = []
        for cel, nazwa, wartosc in (
            (pauza, "KORZEN", self.korzen),
            (pauza.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def test_start_przedluzenie_stan_stop(self):
        t0 = datetime(2026, 11, 28, 10, 0, 0)
        kod = pauza.main(
            ["start", "--kto", "agent_0006", "--powod", "wdrozenie ZAD-1087", "--max-min", "60"],
            teraz=t0,
        )
        self.assertEqual(kod, 0)
        plik = pauza.plik_pauzy()
        self.assertEqual(plik, self.korzen / "_logi" / "pauza_ciezkiej_pracy.json")
        self.assertTrue(plik.is_file())
        dane = json.loads(plik.read_text(encoding="utf-8"))
        self.assertEqual(dane, {
            "kto": "agent_0006",
            "powod": "wdrozenie ZAD-1087",
            "od": "2026-11-28T10:00:00",
            "do": "2026-11-28T11:00:00",
        })

        # stan przy aktywnej pauzie
        self.komunikaty.clear()
        self.assertEqual(pauza.main(["stan"], teraz=t0 + timedelta(minutes=10)), 0)
        self.assertIn("pauza aktywna: agent_0006 (wdrozenie ZAD-1087)", self.komunikaty[0])

        # ponowny start przedluza 'do' i nadpisuje kto/powod
        t1 = t0 + timedelta(minutes=30)
        kod2 = pauza.main(
            ["start", "--kto", "agent_0015", "--powod", "migracja bazy", "--max-min", "120"],
            teraz=t1,
        )
        self.assertEqual(kod2, 0)
        dane2 = json.loads(plik.read_text(encoding="utf-8"))
        self.assertEqual(dane2["kto"], "agent_0015")
        self.assertEqual(dane2["powod"], "migracja bazy")
        self.assertEqual(dane2["od"], "2026-11-28T10:00:00")
        self.assertEqual(dane2["do"], "2026-11-28T12:30:00")

        # stop usuwa plik, a stan wypisuje brak aktywnej pauzy
        self.komunikaty.clear()
        self.assertEqual(pauza.main(["stop"]), 0)
        self.assertFalse(plik.exists())
        self.assertEqual(pauza.main(["stan"], teraz=t1), 0)
        self.assertEqual(self.komunikaty[-1], "brak aktywnej pauzy")

    def test_domyslny_max_min_i_zly_max_min_kod_2(self):
        t0 = datetime(2026, 11, 28, 12, 0, 0)
        for zly in ("0", "-5", "481", "abc", "12.5"):
            with self.subTest(max_min=zly):
                kod = pauza.main(
                    ["start", "--kto", "agent_0006", "--powod", "test", "--max-min", zly],
                    teraz=t0,
                )
                self.assertEqual(kod, 2)
                self.assertFalse(pauza.plik_pauzy().exists())

        # puste --kto lub --powod albo zla akcja -> kod 2
        self.assertEqual(pauza.main(["start", "--kto", "  ", "--powod", "x"], teraz=t0), 2)
        self.assertEqual(pauza.main(["start", "--kto", "a", "--powod", ""], teraz=t0), 2)
        self.assertEqual(pauza.main(["nieznana"]), 2)

        # domyslny --max-min to 120 min
        self.assertEqual(pauza.main(["start", "--kto", "agent_0006", "--powod", "domyslny"], teraz=t0), 0)
        dane = json.loads(pauza.plik_pauzy().read_text(encoding="utf-8"))
        self.assertEqual(dane["do"], "2026-11-28T14:00:00")

    def test_aktywna_swiezy_przeterminowany_uszkodzony_i_blad_odczytu(self):
        t0 = datetime(2026, 11, 28, 10, 0, 0)
        self.assertIsNone(pauza.aktywna(teraz=t0))

        # swiezy plik -> slownik
        pauza.start("agent_0006", "wdrozenie", max_min=30, teraz=t0)
        akt = pauza.aktywna(teraz=t0 + timedelta(minutes=29))
        self.assertIsNotNone(akt)
        self.assertEqual(akt["kto"], "agent_0006")
        self.assertEqual(akt["powod"], "wdrozenie")

        # przeterminowany plik (teraz >= do) -> None
        self.assertIsNone(pauza.aktywna(teraz=t0 + timedelta(minutes=30)))
        self.assertIsNone(pauza.aktywna(teraz=t0 + timedelta(minutes=45)))

        # uszkodzony JSON (swiezy vs stary)
        plik = pauza.plik_pauzy()
        plik.write_text("{zepsuty json", encoding="utf-8")
        mtime = t0.timestamp()
        os.utime(plik, (mtime, mtime))
        akt_uszk = pauza.aktywna(teraz=mtime + 119 * 60)
        self.assertIsNotNone(akt_uszk)
        self.assertTrue(akt_uszk.get("uszkodzony"))
        self.assertIsNone(pauza.aktywna(teraz=mtime + 120 * 60))

        # poprawny JSON bez pola 'do' (swiezy vs stary)
        plik.write_text(json.dumps({"kto": "agent_0006", "powod": "brak do"}), encoding="utf-8")
        os.utime(plik, (mtime, mtime))
        self.assertIsNotNone(pauza.aktywna(teraz=mtime + 10 * 60))
        self.assertIsNone(pauza.aktywna(teraz=mtime + 121 * 60))

        # blad odczytu (np. OSError) nie zatrzymuje kolejki -> None
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("brak dostepu")):
            self.assertIsNone(pauza.aktywna(teraz=mtime + 60))

    def test_uruchomienie_izolowane_zly_max_min_kod_2(self):
        r = subprocess.run(
            [sys.executable, "-I", str(KOD / "pauza.py"),
             "start", "--kto", "agent_0006", "--powod", "test", "--max-min", "500"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(r.returncode, 2)


class TestOdbiorAutoPauza(BazaAuto):
    """odbior_auto.py podczas pauzy i po jej zakonczeniu."""

    def setUp(self):
        super().setUp()
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = []
        self.zapisz_cfg()

    def test_pauza_wstrzymuje_bramke_a_po_pauzie_przechodzi(self):
        self.dodaj_odebrane(3)
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        pauza.start("agent_0006", "wdrozenie ZAD-1087", max_min=120, korzen=self.korzen)
        with mock.patch.object(odbior_auto, "zajmij_blokade", wraps=odbior_auto.zajmij_blokade) as lock_fn:
            self.assertEqual(self.uruchom_auto(), 0)
            lock_fn.assert_not_called()

        self.assertFalse((folder / "AUTO.json").exists())
        self.assertFalse((folder / "AUTO_trwa").exists())
        self.assertFalse((self.korzen / "_logi" / "bramka.lock").exists())
        self.sprawdz_czysto(id_, folder)
        log_txt = (self.korzen / "_logi" / "bramka.log").read_text(encoding="utf-8")
        self.assertEqual(log_txt.count("bramka czeka: pauza (agent_0006: wdrozenie ZAD-1087) do "), 1)

        # po zakonczeniu pauzy ten sam wynik przechodzi bramke
        pauza.stop(korzen=self.korzen)
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(id_, folder)
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["poziom"], "A")

    def test_trwajaca_bramka_konczy_sie_normalnie_kolejna_czeka(self):
        self.dodaj_odebrane(3)
        self.paczka_md("ZAD-101", dozwolone=("web/...",))
        self.paczka_md("ZAD-102", dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        f1 = self.utworz_wynik("ZAD-101", patch=patch)
        f2 = self.utworz_wynik("ZAD-102", patch=patch)

        oryg = odbior_auto.uruchom_polecenia_bramki

        def wlacz_pauze_w_trakcie(bramka_cfg, kopia, wynik_dir):
            pauza.start("agent_0006", "wdrozenie w trakcie", max_min=60, korzen=self.korzen)
            return oryg(bramka_cfg, kopia, wynik_dir)

        with mock.patch.object(odbior_auto, "uruchom_polecenia_bramki", side_effect=wlacz_pauze_w_trakcie):
            self.assertEqual(self.uruchom_auto(), 0)

        self.assertTrue((f1 / "AUTO.json").is_file())
        self.assertEqual(self.wczytaj_auto(f1)["bramka"], "zielona")
        self.assertFalse((f2 / "AUTO.json").exists())
        self.assertFalse((f2 / "AUTO_trwa").exists())
        self.sprawdz_czysto("ZAD-101", f1)
        self.sprawdz_czysto("ZAD-102", f2)


class TestRelayPauza(RelayTestu):
    """relay_antigravity.py podczas pauzy i po jej zakonczeniu."""

    def _log_relaya(self):
        plik = self.korzen / "_logi" / f"relay_{self.AGENT}.log"
        return plik.read_text(encoding="utf-8") if plik.is_file() else ""

    def test_pauza_wstrzymuje_paczke_z_repo_a_dokumentowa_startuje(self):
        self.ustaw(rownolegle=3)
        self.paczka("ZAD-1", Typ="kod")
        self.paczka("ZAD-2", Typ="dokument")

        pauza.start("agent_0006", "wdrozenie ZAD-1087", max_min=120, korzen=self.korzen)
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-2 (document package, no repository", self.rozmowy[0]["tekst"])
        self.assertNotIn("ZAD-1", self.rozmowy[0]["tekst"])
        self.assertFalse((self.lane / "prace" / "ZAD-1").exists())
        self.assertFalse((self.lane / "TESTY_BAZA").exists())

        # drugi bieg w trakcie tej samej pauzy nie dubluje wpisu w logu dla ZAD-1
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self._log_relaya().count("ZAD-1 czeka: pauza (agent_0006) do "), 1)

        # po pauzie paczka z repozytorium dostaje kopie i startuje
        pauza.stop(korzen=self.korzen)
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 2)
        self.assertIn("ZAD-1 (work in prace\\ZAD-1\\repo)", self.rozmowy[1]["tekst"])
        self.assertTrue((self.lane / "prace" / "ZAD-1" / "repo").is_dir())

    def test_uruchom_bramke_nie_startuje_podczas_pauzy(self):
        self.ustaw(bramka={"polecenia": []})
        zapisz(self.lane / "output" / "ZAD-50_2026-11-28" / "DONE.json", json.dumps({"id": "ZAD-50", "status": "ok"}))
        pasy_plik = self.korzen / "_narzedzia" / "pasy.json"

        pauza.start("agent_0006", "wdrozenie", max_min=60, korzen=self.korzen)
        with mock.patch.object(relay.eksport, "uruchom_w_tle") as tlo:
            self.assertFalse(relay.uruchom_bramke_jesli_trzeba(self.AGENT, self.lane, pasy_plik, False))
            tlo.assert_not_called()

            pauza.stop(korzen=self.korzen)
            self.assertTrue(relay.uruchom_bramke_jesli_trzeba(self.AGENT, self.lane, pasy_plik, False))
            self.assertEqual(tlo.call_count, 1)


class TestOdbiorPauza(BazaTestu):
    """odbior.py: bez odswiezania repo\\ i czekanie na AUTO.json w czasie pauzy."""

    def test_odbior_nie_odswieza_repo_i_czeka_na_auto_w_pauzie(self):
        self.cfg["pasy"]["pas_kod"]["bramka"] = {"polecenia": []}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")

        # wynik bez AUTO.json starszy niz 45 min + wynik z AUTO.json
        f_bez = self.wynik("ZAD-10_2026-11-28", {"id": "ZAD-10", "status": "ok", "podsumowanie": "czeka"})
        stare = time.time() - 50 * 60
        os.utime(f_bez / "DONE.json", (stare, stare))
        f_z = self.wynik("ZAD-11_2026-11-28", {"id": "ZAD-11", "status": "ok", "podsumowanie": "gotowe"})
        zapisz(f_z / "AUTO.json", json.dumps({"bramka": "zielona", "poziom": "A", "galaz": "gemini-ZAD-11"}))

        pauza.start("agent_0006", "wdrozenie", max_min=120, korzen=self.korzen)
        self.assertEqual(self.odbior(), 0)
        # ZAD-11 zgloszone (zaczep notatek i _nowe.json), ZAD-10 nadal czeka mimo > 45 min
        self.assertEqual([w["json"]["id"] for w in self.wywolania()], ["ZAD-11"])
        self.assertEqual([w["folder"] for w in self.nowe()], ["ZAD-11_2026-11-28"])
        # migawka repo\ pasa NIE zostala odswiezona/utworzona podczas pauzy
        self.assertFalse((self.pas / "repo").exists())

        # po zakonczeniu pauzy odbior odswieza migawke repo\ i zglasza przeterminowane ZAD-10
        pauza.stop(korzen=self.korzen)
        zapisz(self.zrodlo / "po_pauzie.txt", "ok\n")
        commit(self.zrodlo, "po pauzie")
        self.assertEqual(self.odbior(), 0)
        self.assertTrue((self.pas / "repo" / "po_pauzie.txt").is_file())
        self.assertEqual([w["json"]["id"] for w in self.wywolania()], ["ZAD-11", "ZAD-10"])


class TestCzekajPauza(BazaTestu):
    """czekaj.czekaj: limit 45 min na AUTO.json nie biegnie w czasie pauzy, komunikat raz, puls bez zmian."""

    def setUp(self):
        super().setUp()
        self.tlo = []
        self.komunikaty = []
        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen),
            (czekaj, "PASY", self.cfg_plik),
            (czekaj, "CO_ILE_S", 0),
            (czekaj.eksport, "uruchom_w_tle", self.tlo.append),
            (czekaj.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)
        self.agent = "pas_kod"

    def test_czekaj_nie_konczy_po_45_min_w_pauzie_a_po_auto_zwraca_0(self):
        self.cfg["pasy"][self.agent]["bramka"] = {"polecenia": []}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")

        t0 = datetime(2026, 11, 28, 10, 0, 0)
        t0_ts = t0.timestamp()
        folder = self.wynik("ZAD-70_2026-11-28", {"id": "ZAD-70", "status": "ok", "podsumowanie": "ok"})
        os.utime(folder / "DONE.json", (t0_ts, t0_ts))

        # pauza na 60 min (dluzej niz limit 45 min czekania na AUTO.json)
        dane_pauzy = pauza.start("agent_0006", "wdrozenie ZAD-1087", max_min=60, teraz=t0, korzen=self.korzen)

        zegar = [t0_ts]
        kroki = []

        def spij(_s):
            kroki.append(zegar[0] - t0_ts)
            n = len(kroki)
            if n == 1:
                zegar[0] = t0_ts + 25 * 60     # w pauzie
            elif n == 2:
                zegar[0] = t0_ts + 50 * 60     # ponad 45 min, nadal w pauzie -> nie konczy!
            elif n == 3:
                zegar[0] = t0_ts + 61 * 60     # koniec pauzy -> uruchamia odbior_auto.py i czeka dalej
            elif n == 4:
                # nadal brak AUTO.json 5 min po pauzie, dopiero teraz sie pojawia
                zegar[0] = t0_ts + 66 * 60
                zapisz(
                    folder / "AUTO.json",
                    json.dumps({"bramka": "zielona", "poziom": "A", "galaz": "gemini-ZAD-70"}),
                )

        with mock.patch.object(czekaj.time, "time", side_effect=lambda: zegar[0]):
            kod = czekaj.czekaj(self.agent, "ZAD-70", timeout_min=240, spij=spij)

        self.assertEqual(kod, 0)
        self.assertEqual(len(kroki), 4)
        # linia o pauzie wypisana dokladnie raz
        oczek_linia = (
            f"kolejka: pauza ciezkiej pracy (agent_0006: wdrozenie ZAD-1087) "
            f"do {dane_pauzy['do']}; bramka ruszy po niej"
        )
        self.assertEqual(self.komunikaty.count(oczek_linia), 1)
        # odbior_auto.py uruchomione raz po koncu pauzy
        auto_starty = [c for c in self.tlo if str(c[2]).endswith("odbior_auto.py")]
        self.assertEqual(len(auto_starty), 1)
        self.assertTrue(any("bramka: zielona" in k for k in self.komunikaty))

    def test_kontrola_pulsu_dziala_bez_zmian_w_pauzie(self):
        pauza.start("agent_0006", "wdrozenie", max_min=60, korzen=self.korzen)
        kod = czekaj.czekaj(self.agent, "ZAD-71", timeout_min=10, spij=lambda _s: None)
        self.assertEqual(kod, 4)
        self.assertEqual(
            sum(1 for k in self.komunikaty if k.startswith("kolejka: pauza ciezkiej pracy ")),
            1,
        )
        self.assertTrue(any("KOLEJKA NIE ODBIERA" in k for k in self.komunikaty))


if __name__ == "__main__":
    unittest.main()
