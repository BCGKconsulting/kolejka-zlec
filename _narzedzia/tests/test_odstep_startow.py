"""Testy odstepu miedzy startami rozmow relaya i pingow pul. Zegar jest symulowany."""
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pas import RelayTestu, zapisz  # noqa: E402
import okna_pul  # noqa: E402
import relay_antigravity as relay  # noqa: E402


class BazaOdstepu(RelayTestu):
    """Dwa pasy relaya (agent_0099 i agent_0098), paczki Typ dokument (bez kopii roboczych), odstep 45 s."""
    AGENT2 = "agent_0098"

    def setUp(self):
        super().setUp()
        p = mock.patch.object(okna_pul, "ODSTEP_STARTOW_S", 45)      # RelayTestu wylacza odstep; tu jest wlaczony
        p.start()
        self.addCleanup(p.stop)
        self.cfg["ping_pul"] = False
        self.cfg["pasy"][self.AGENT2] = {"zrodlo": str(self.zrodlo), "galaz": "main", "rownolegle": 10}
        self.ustaw(rownolegle=10)
        self.lane2 = self.korzen / self.AGENT2
        (self.lane2 / "input").mkdir(parents=True)
        (self.lane2 / "output").mkdir()
        self.t0 = time.time()
        self.zegar = [self.t0]
        p = mock.patch.object(time, "time", side_effect=lambda: self.zegar[0])
        p.start()
        self.addCleanup(p.stop)

    def paczka_w(self, lane, id_):
        p = lane / "input" / id_
        zapisz(p / "PACZKA.md", "# P\n- **Typ:** dokument\n")
        zapisz(p / "GOTOWA", "")
        self.nr += 1
        t = self.t0 - 1000 + self.nr
        os.utime(p / "GOTOWA", (t, t))

    def bieg(self, agent, *extra):
        return relay.main(["--agent", agent, *extra])

    def log_pasa(self, agent):
        plik = self.korzen / "_logi" / f"relay_{agent}.log"
        return plik.read_text(encoding="utf-8") if plik.is_file() else ""

    def znacznik(self):
        return json.loads((self.korzen / "_logi" / "ostatni_start.json").read_text(encoding="utf-8"))


class TestOdstepMiedzyPasami(BazaOdstepu):
    def test_dwie_paczki_w_tej_samej_sekundzie_startuje_jedna(self):
        self.paczka_w(self.lane, "ZAD-A")
        self.paczka_w(self.lane2, "ZAD-B")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.bieg(self.AGENT2), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-A", self.rozmowy[0]["tekst"])
        self.assertEqual(self.znacznik()["ts"], self.t0)
        self.assertIn("ZAD-B czeka: odstep startow (jeszcze 45 s)", self.log_pasa(self.AGENT2))
        self.assertTrue((self.lane2 / "input" / "ZAD-B" / "GOTOWA").is_file())     # paczka zostaje w kolejce
        self.assertFalse((self.lane2 / "input" / "ZAD-B" / relay.ZNACZNIK_ANTIGRAVITY).exists())

        self.zegar[0] = self.t0 + 30                                  # bieg po 30 s: nadal czeka, wpis z reszta czasu
        self.bieg(self.AGENT2)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-B czeka: odstep startow (jeszcze 15 s)", self.log_pasa(self.AGENT2))
        self.assertEqual(self.znacznik()["ts"], self.t0)              # czekanie nie przesuwa znacznika

        self.zegar[0] = self.t0 + 60                                  # kolejny bieg po minucie: odstep minal
        self.bieg(self.AGENT2)
        self.assertEqual(len(self.rozmowy), 2)
        self.assertIn("ZAD-B", self.rozmowy[1]["tekst"])
        self.assertEqual(self.znacznik()["ts"], self.t0 + 60)
        self.assertEqual(self.log_pasa(self.AGENT2).count("ZAD-B czeka"), 2)

    def test_dokladnie_po_odstepie_mozna_startowac(self):
        self.paczka_w(self.lane, "ZAD-A")
        self.paczka_w(self.lane2, "ZAD-B")
        self.bieg(self.AGENT)
        self.zegar[0] = self.t0 + 44
        self.bieg(self.AGENT2)
        self.assertEqual(len(self.rozmowy), 1)
        self.zegar[0] = self.t0 + 45
        self.bieg(self.AGENT2)
        self.assertEqual(len(self.rozmowy), 2)

    def test_dry_run_sprawdza_odstep_ale_go_nie_zajmuje(self):
        self.paczka_w(self.lane, "ZAD-A")
        self.paczka_w(self.lane2, "ZAD-B")
        self.bieg(self.AGENT)
        self.zegar[0] = self.t0 + 30
        self.assertEqual(self.bieg(self.AGENT2, "--dry-run"), 0)
        self.assertIn("[dry-run] ZAD-B czeka: odstep startow (jeszcze 15 s)", self.log_pasa(self.AGENT2))
        self.assertEqual(self.znacznik()["ts"], self.t0)
        self.zegar[0] = self.t0 + 50
        self.bieg(self.AGENT2, "--dry-run")
        self.assertIn("[dry-run] wyzwolilbym rozmowe", self.log_pasa(self.AGENT2))
        self.assertEqual(self.znacznik()["ts"], self.t0)
        self.assertEqual(len(self.rozmowy), 1)


class TestPiecPaczekBezUtkniecia(BazaOdstepu):
    def test_pieciu_paczek_jedna_na_bieg_i_wszystkie_ruszaja(self):
        for i in range(1, 6):
            self.paczka_w(self.lane, f"ZAD-{i}")
        starty = []
        for n in range(8):                                            # relay chodzi co minute
            self.zegar[0] = self.t0 + 60 * n
            self.assertEqual(self.bieg(self.AGENT), 0)
            starty.append(len(self.rozmowy))
        self.assertEqual(starty, [1, 2, 3, 4, 5, 5, 5, 5])
        self.assertEqual(sorted(sum(self.paczki_rozmow_dokument(), [])), [f"ZAD-{i}" for i in range(1, 6)])
        log = self.log_pasa(self.AGENT)
        self.assertEqual(log.count("ZAD-5 czeka: odstep startow"), 4)    # biegi 0-3, jedna linia na paczke na bieg
        self.assertEqual(log.count("ZAD-1 czeka: odstep startow"), 0)    # pierwsza startuje od razu
        self.assertEqual(self.znacznik()["ts"], self.t0 + 60 * 4)

    def test_w_jednym_biegu_startuje_tylko_jedna_a_reszta_ma_wpis(self):
        for i in range(1, 4):
            self.paczka_w(self.lane, f"ZAD-{i}")
        self.bieg(self.AGENT)
        self.assertEqual(len(self.rozmowy), 1)
        log = self.log_pasa(self.AGENT)
        for i in (2, 3):
            self.assertEqual(log.count(f"ZAD-{i} czeka: odstep startow (jeszcze 45 s)"), 1)

    def paczki_rozmow_dokument(self):
        import re
        return [re.findall(r"(\S+) \(document package", r["tekst"]) for r in self.rozmowy]


class TestZarezerwujStart(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.korzen = Path(tempfile.mkdtemp(prefix="odstep_"))
        self.addCleanup(shutil.rmtree, self.korzen, ignore_errors=True)

    def test_kolejne_rezerwacje(self):
        z = lambda teraz: okna_pul.zarezerwuj_start(self.korzen, teraz=teraz, odstep=45)    # noqa: E731
        self.assertEqual(z(1000.0), 0)
        self.assertEqual(z(1000.0), 45)
        self.assertEqual(z(1020.5), 25)                               # w gore do pelnych sekund
        self.assertEqual(z(1044.9), 1)
        self.assertEqual(z(1045.0), 0)
        self.assertEqual(z(1050.0), 40)

    def test_pozostalo_do_startu_tylko_odczyt(self):
        okna_pul.zarezerwuj_start(self.korzen, teraz=1000.0, odstep=45)
        self.assertEqual(okna_pul.pozostalo_do_startu(self.korzen, teraz=1010.0, odstep=45), 35)
        self.assertEqual(okna_pul.pozostalo_do_startu(self.korzen, teraz=1010.0, odstep=45), 35)
        self.assertEqual(okna_pul.pozostalo_do_startu(self.korzen, teraz=1045.0, odstep=45), 0)

    def test_znacznik_z_przyszlosci_nie_blokuje_dluzej_niz_odstep(self):
        okna_pul.zarezerwuj_start(self.korzen, teraz=5000.0, odstep=45)
        self.assertEqual(okna_pul.zarezerwuj_start(self.korzen, teraz=100.0, odstep=45), 45)

    def test_uszkodzony_znacznik_nie_blokuje(self):
        zapisz(okna_pul.plik_ostatniego_startu(self.korzen), "{to nie json")
        self.assertEqual(okna_pul.zarezerwuj_start(self.korzen, teraz=1000.0, odstep=45), 0)
        self.assertEqual(json.loads(okna_pul.plik_ostatniego_startu(self.korzen).read_text("utf-8"))["ts"], 1000.0)

    def test_rownolegle_rezerwacje_daja_dokladnie_jeden_start(self):
        wyniki = []

        def praca():
            wyniki.append(okna_pul.zarezerwuj_start(self.korzen, teraz=1000.0, odstep=45))

        watki = [threading.Thread(target=praca) for _ in range(8)]
        for w in watki:
            w.start()
        for w in watki:
            w.join()
        self.assertEqual(len(wyniki), 8)
        self.assertEqual(wyniki.count(0), 1, wyniki)
        pozostale = [w for w in wyniki if w != 0]
        self.assertEqual(len(pozostale), 7, wyniki)
        # pozostale: 45 (odstep trwa) albo 1 (blokada zajeta dluzej niz ODSTEP_BLOKADA_CZEKAJ_S pod obciazeniem)
        self.assertTrue(all(w > 0 and w in (1, 45) for w in pozostale), wyniki)
        self.assertFalse(okna_pul.plik_blokady_startu(self.korzen).exists())

    def test_zajeta_blokada_daje_krotkie_oczekiwanie_a_martwa_jest_przejmowana(self):
        lock = okna_pul.plik_blokady_startu(self.korzen)
        zapisz(lock, "obcy")
        with mock.patch.object(okna_pul, "ODSTEP_BLOKADA_CZEKAJ_S", 0.1):
            self.assertEqual(okna_pul.zarezerwuj_start(self.korzen, teraz=1000.0, odstep=45), 1)
        stare = time.time() - okna_pul.ODSTEP_BLOKADA_MAX_S - 5
        os.utime(lock, (stare, stare))
        self.assertEqual(okna_pul.zarezerwuj_start(self.korzen, teraz=1000.0, odstep=45), 0)


class TestPingRespektujeOdstep(BazaOdstepu):
    def test_ping_czeka_po_starcie_i_rusza_po_odstepie(self):
        self.cfg["ping_pul"] = self.AGENT
        zapisz(self.cfg_plik, json.dumps(self.cfg))
        piny, komunikaty = [], []

        def rozmowa(exe, model, tytul, tekst):
            piny.append(model)
            return 0, json.dumps({"conversationId": f"aaaaaaaa-bbbb-cccc-dddd-{len(piny):012d}"}), ""

        def ping():
            return okna_pul.sprawdz_i_pinguj(self.korzen, self.AGENT, self.cfg_plik, "agentapi", rozmowa,
                                             lambda agent, tekst: komunikaty.append(tekst), teraz=self.zegar[0])

        self.assertEqual(len(ping()), 1)                              # claude: start; gemini czeka na odstep
        self.assertEqual(piny, ["claude-sonnet-5-5-high"])
        self.assertIn("ping puli gemini czeka: odstep startow (jeszcze 45 s)", komunikaty)
        self.zegar[0] = self.t0 + 45
        self.assertEqual(len(ping()), 1)
        self.assertEqual(piny, ["claude-sonnet-5-5-high", "gemini-4-neon-high"])

    def test_start_paczki_wstrzymuje_ping(self):
        okna_pul.zarezerwuj_start(self.korzen, agent=self.AGENT2)     # paczka wystartowala w tej sekundzie
        self.cfg["ping_pul"] = self.AGENT
        zapisz(self.cfg_plik, json.dumps(self.cfg))
        komunikaty = []
        wynik = okna_pul.sprawdz_i_pinguj(
            self.korzen, self.AGENT, self.cfg_plik, "agentapi", lambda *a: self.fail("ping nie powinien ruszyc"),
            lambda agent, tekst: komunikaty.append(tekst), teraz=self.zegar[0])
        self.assertEqual(wynik, [])
        self.assertEqual(sum("czeka: odstep startow" in k for k in komunikaty), 2)    # claude i gemini


if __name__ == "__main__":
    unittest.main()
