"""Testy wykrywania zatrzymanej kolejki: relay.puls, czekaj.py (kod 4) i zlec.py."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pas import BazaTestu, zapisz  # noqa: E402
import czekaj  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import zlec  # noqa: E402


class TestPulsRelaya(BazaTestu):
    """Znak zycia kolejki (<pas>/relay.puls) zapisywany przez relay_antigravity.main()."""

    def setUp(self):
        super().setUp()
        self.lane = self.korzen / "agent_0099"
        self.lane.mkdir()

    def test_zwykly_bieg_tworzy_i_odswieza_puls(self):
        puls = self.lane / "relay.puls"
        wywolania = []
        with mock.patch.object(relay, "KORZEN", self.korzen), \
                mock.patch.object(relay, "_main", lambda argv=None: wywolania.append(1) or 0):
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 1)
            self.assertTrue(puls.is_file())
            pierwszy = puls.read_text(encoding="utf-8").strip()
            datetime.fromisoformat(pierwszy)

            # odswiezenie starego pliku pulsu
            zapisz(puls, "2020-01-01T00:00:00\n")
            stary = time.time() - 600
            os.utime(puls, (stary, stary))
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 2)
            self.assertNotEqual(puls.read_text(encoding="utf-8").strip(), "2020-01-01T00:00:00")
            self.assertTrue(czekaj.kolejka_zyje(self.lane))

    def test_dry_run_nie_tworzy_pulsu(self):
        puls = self.lane / "relay.puls"
        with mock.patch.object(relay, "KORZEN", self.korzen), \
                mock.patch.object(relay, "_main", return_value=0):
            self.assertEqual(relay.main(["--agent", "agent_0099", "--dry-run"]), 0)
            self.assertFalse(puls.exists())

    def test_zajeta_blokada_i_tak_odswieza_puls(self):
        puls = self.lane / "relay.puls"
        zapisz(self.lane / "relay.lock", "12345")
        zapisz(puls, "2020-01-01T00:00:00\n")
        stary = time.time() - 600
        os.utime(puls, (stary, stary))
        wywolania = []
        with mock.patch.object(relay, "KORZEN", self.korzen), \
                mock.patch.object(relay, "_main", lambda argv=None: wywolania.append(1) or 0):
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 0)
            self.assertTrue((self.lane / "relay.lock").is_file())
            self.assertNotEqual(puls.read_text(encoding="utf-8").strip(), "2020-01-01T00:00:00")
            self.assertTrue(czekaj.kolejka_zyje(self.lane))

    def test_blad_zapisu_pulsu_nie_zatrzymuje_kolejki(self):
        (self.lane / "relay.puls").mkdir()  # katalog zamiast pliku -> OSError przy zapisie
        wywolania = []
        with mock.patch.object(relay, "KORZEN", self.korzen), \
                mock.patch.object(relay, "_main", lambda argv=None: wywolania.append(1) or 0):
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 1)


class TestKolejkaZyje(unittest.TestCase):
    """Sprawdzanie swiezosci pliku relay.puls w czekaj.kolejka_zyje()."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="puls_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_brak_pliku(self):
        self.assertFalse(czekaj.kolejka_zyje(self.tmp))

    def test_plik_swiezy(self):
        puls = self.tmp / "relay.puls"
        puls.write_text("2026-11-27T10:00:00\n", encoding="utf-8")
        mtime = puls.stat().st_mtime
        self.assertTrue(czekaj.kolejka_zyje(self.tmp))
        self.assertTrue(czekaj.kolejka_zyje(self.tmp, teraz=mtime + czekaj.PULS_MAX_S - 1))

    def test_plik_starszy_niz_puls_max_s(self):
        puls = self.tmp / "relay.puls"
        puls.write_text("2026-11-27T09:00:00\n", encoding="utf-8")
        mtime = puls.stat().st_mtime
        self.assertFalse(czekaj.kolejka_zyje(self.tmp, teraz=mtime + czekaj.PULS_MAX_S))
        self.assertFalse(czekaj.kolejka_zyje(self.tmp, teraz=mtime + czekaj.PULS_MAX_S + 10))
        stary = time.time() - czekaj.PULS_MAX_S - 5
        os.utime(puls, (stary, stary))
        self.assertFalse(czekaj.kolejka_zyje(self.tmp))


class TestCzekajPuls(BazaTestu):
    """Kod 4 w czekaj(), zerowanie licznika po powrocie pulsu i brak sprawdzania przy DONE.json."""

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

    def test_bez_wyniku_i_bez_pulsu_kod_4_po_probach(self):
        obroty = []
        kod = czekaj.czekaj(self.agent, "ZAD-40", timeout_min=10, spij=lambda _s: obroty.append(1))
        self.assertEqual(kod, 4)
        self.assertEqual(len(obroty), czekaj.BRAK_PULSU_PROB - 1)
        self.assertEqual(self.komunikaty, [
            "KOLEJKA NIE ODBIERA: Antigravity nie dziala albo automat pasu pas_kod jest wylaczony "
            "(ostatni znak zycia: brak).",
            "Paczka ZAD-40 zostaje w kolejce i ruszy sama po uruchomieniu Antigravity.",
            "Uruchom aplikacje Antigravity (relay dziala w jej sidecarze). Wynik trafi wtedy do _nowe.json; "
            "mozesz tez ponownie uruchomic czekaj.py.",
        ])

    def test_stary_puls_wypisuje_czas_z_pliku(self):
        puls = self.pas / "relay.puls"
        zapisz(puls, "2026-11-27T08:15:00\n")
        stary = time.time() - czekaj.PULS_MAX_S - 60
        os.utime(puls, (stary, stary))
        kod = czekaj.czekaj(self.agent, "ZAD-41", timeout_min=10, spij=lambda _s: None)
        self.assertEqual(kod, 4)
        self.assertIn("(ostatni znak zycia: 2026-11-27T08:15:00).", self.komunikaty[0])

    def test_swiezy_puls_nie_daje_kodu_4_konczy_kodem_3(self):
        zapisz(self.pas / "relay.puls", "2026-11-27T10:00:00\n")
        start = time.time()
        zegar = [start]
        obroty = []

        def spij(_s):
            obroty.append(1)
            # wiecej obrotow niz BRAK_PULSU_PROB, zanim minie timeout_min=1
            zegar[0] += 2

        with mock.patch.object(czekaj.time, "time", side_effect=lambda: zegar[0]):
            kod = czekaj.czekaj(self.agent, "ZAD-42", timeout_min=1, spij=spij)
        self.assertEqual(kod, 3)
        self.assertGreater(len(obroty), czekaj.BRAK_PULSU_PROB)

    def test_puls_odzywa_w_trakcie_zeruje_licznik(self):
        puls = self.pas / "relay.puls"
        obroty = []

        def spij(_s):
            obroty.append(1)
            n = len(obroty)
            if n == czekaj.BRAK_PULSU_PROB - 2:
                zapisz(puls, "2026-11-27T10:01:00\n")  # kolejka odzywa -> zeruje licznik
            elif n == czekaj.BRAK_PULSU_PROB - 1:
                puls.unlink()                          # potem znow martwa -> pelne BRAK_PULSU_PROB obrotow

        kod = czekaj.czekaj(self.agent, "ZAD-43", timeout_min=10, spij=spij)
        self.assertEqual(kod, 4)
        oczekiwane_spij = (czekaj.BRAK_PULSU_PROB - 2) + 1 + (czekaj.BRAK_PULSU_PROB - 1)
        self.assertEqual(len(obroty), oczekiwane_spij)

    def test_wynik_done_od_poczatku_bez_pulsu_zwraca_0(self):
        self.wynik("ZAD-44_2026-11-27", {"id": "ZAD-44", "status": "ok", "podsumowanie": "ok"})
        self.assertFalse((self.pas / "relay.puls").exists())
        self.assertEqual(czekaj.czekaj(self.agent, "ZAD-44", timeout_min=10, spij=lambda _s: None), 0)

    def test_czekanie_na_auto_po_done_nie_sprawdza_pulsu(self):
        self.cfg["pasy"]["pas_kod"]["bramka"] = {"polecenia": []}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        folder = self.wynik("ZAD-45_2026-11-27", {"id": "ZAD-45", "status": "ok", "podsumowanie": "ok"})
        kroki = []

        def spij(_s):
            kroki.append(1)
            if len(kroki) == czekaj.BRAK_PULSU_PROB + 3:
                zapisz(folder / "AUTO.json", json.dumps({"bramka": "zielona", "poziom": "A", "galaz": "g"}))

        kod = czekaj.czekaj(self.agent, "ZAD-45", timeout_min=10, spij=spij)
        self.assertEqual(kod, 0)
        self.assertGreater(len(kroki), czekaj.BRAK_PULSU_PROB)


class TestZlecPuls(unittest.TestCase):
    """Zachowanie zlec.py --bez-czekania i przekazywanie kodu 4 z czekaj()."""

    AGENT = "agent_0027"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zlec_puls_"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.korzen = self.tmp / "korzen"
        self.pas_dir = self.korzen / self.AGENT
        (self.pas_dir / "input").mkdir(parents=True)
        (self.pas_dir / "output").mkdir(parents=True)
        self.cfg_plik = self.tmp / "pasy.json"
        self.cfg_plik.write_text(
            json.dumps({"korzen": str(self.korzen), "pasy": {self.AGENT: {"bez_repo": True}}}),
            encoding="utf-8",
        )
        self.komunikaty = []
        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen),
            (czekaj, "PASY", self.cfg_plik),
            (zlec.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def test_bez_czekania_zywa_kolejka_zwraca_0(self):
        (self.pas_dir / "relay.puls").write_text("2026-11-27T10:00:00\n", encoding="utf-8")
        kod = zlec.main([self.AGENT, "ZAD-901", "--cel", "Test zywa", "--bez-czekania"])
        self.assertEqual(kod, 0)
        folder = self.pas_dir / "input" / "ZAD-901"
        self.assertTrue((folder / "PACZKA.md").is_file())
        self.assertTrue((folder / "GOTOWA").is_file())
        self.assertFalse(any("KOLEJKA NIE ODBIERA" in k for k in self.komunikaty))

    def test_bez_czekania_martwa_kolejka_zwraca_4_i_zostawia_paczke(self):
        kod = zlec.main([self.AGENT, "ZAD-902", "--cel", "Test martwa", "--bez-czekania"])
        self.assertEqual(kod, 4)
        folder = self.pas_dir / "input" / "ZAD-902"
        self.assertTrue((folder / "PACZKA.md").is_file())
        self.assertTrue((folder / "GOTOWA").is_file())
        self.assertEqual(self.komunikaty[-3:], [
            f"KOLEJKA NIE ODBIERA: Antigravity nie dziala albo automat pasu {self.AGENT} jest wylaczony "
            "(ostatni znak zycia: brak).",
            "Paczka ZAD-902 zostaje w kolejce i ruszy sama po uruchomieniu Antigravity.",
            "Uruchom aplikacje Antigravity (relay dziala w jej sidecarze). Wynik trafi wtedy do _nowe.json; "
            "mozesz tez ponownie uruchomic czekaj.py.",
        ])

    def test_bez_czekania_stary_puls_zwraca_4_z_czasem(self):
        puls = self.pas_dir / "relay.puls"
        puls.write_text("2026-11-27T07:30:00\n", encoding="utf-8")
        stary = time.time() - czekaj.PULS_MAX_S - 30
        os.utime(puls, (stary, stary))
        kod = zlec.main([self.AGENT, "ZAD-903", "--cel", "Test stary", "--bez-czekania"])
        self.assertEqual(kod, 4)
        folder = self.pas_dir / "input" / "ZAD-903"
        self.assertTrue((folder / "PACZKA.md").is_file())
        self.assertTrue((folder / "GOTOWA").is_file())
        self.assertIn("(ostatni znak zycia: 2026-11-27T07:30:00).", self.komunikaty[-3])

    def test_zlec_przekazuje_kod_4_z_czekaj(self):
        zapisz(
            self.korzen / "_narzedzia" / "wykonawcy.json",
            json.dumps({"wlaczone": {"antigravity": True, "subskrypcja": False, "api": False}}),
        )
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4) as atrapa:
            kod = zlec.main([self.AGENT, "ZAD-904", "--cel", "Czekaj kod 4"])
        self.assertEqual(kod, 4)
        atrapa.assert_called_once_with(self.AGENT, "ZAD-904", 240, nastepny=None)


if __name__ == "__main__":
    unittest.main()
