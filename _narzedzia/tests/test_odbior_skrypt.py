"""Odbior uruchamiany skryptem z relaya i czyszczenie _nowe.json."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pas import BazaTestu, zapisz  # noqa: E402
import odbior  # noqa: E402
import relay_antigravity as relay  # noqa: E402


class TestOdbiorSkrypt(BazaTestu):
    NAZWA = "ZAD-123_2026-11-26"

    def test_pas_argument(self):
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior("--pas", "nie_ma"), 2)
        self.assertEqual(self.nowe(), [])
        self.assertEqual(self.odbior("--pas", "pas_kod"), 0)
        self.assertEqual([w["folder"] for w in self.nowe()], [self.NAZWA])

    def test_czyszczenie_nowe_po_odbiorze_agenta(self):
        folder = self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(len(self.nowe()), 1)
        self.assertEqual(self.odbior(), 0)                  # bez ODBIOR.md wpis zostaje dla przekaznika
        self.assertEqual(len(self.nowe()), 1)
        zapisz(folder / "ODBIOR.md", "- przyjeta: tak\n")
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(self.nowe(), [])

    def test_relay_uruchamia_odbior(self):
        folder = self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        pas = {"zrodlo": "x", "galaz": "main"}
        # KORZEN modulu wskazuje inny katalog tymczasowy: log relaya ma trafic do korzenia pasa (self.korzen)
        with mock.patch.object(relay.eksport, "uruchom_w_tle") as tlo, \
                mock.patch.object(relay, "KORZEN", self.tmp / "inny_korzen"):
            self.assertTrue(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))
            cmd = tlo.call_args[0][0]
            self.assertTrue(cmd[2].endswith("odbior.py") and cmd[-2:] == ["--pas", "pas_kod"], cmd)
            tlo.reset_mock()
            self.assertFalse(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, True, pas=pas))
            tlo.assert_not_called()                          # dry-run
            self.assertIn("uruchomilbym odbior.py", (self.korzen / "_logi" / "relay_pas_kod.log").read_text("utf-8"))
            # juz zgloszone -> bez startu
            zapisz(self.pas / "_stan_odbioru.json", json.dumps({"odebrane": [self.NAZWA], "zawieszone": []}))
            self.assertFalse(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))
            (self.pas / "_stan_odbioru.json").unlink()
            # pas z bramka: czeka na AUTO.json, potem startuje; po 45 min takze bez AUTO.json
            pas_b = dict(pas, bramka={"polecenia": []})
            self.assertFalse(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas_b))
            zapisz(folder / "AUTO.json", "{}")
            self.assertTrue(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas_b))
            (folder / "AUTO.json").unlink()
            stary = time.time() - 46 * 60
            os.utime(folder / "DONE.json", (stary, stary))
            self.assertTrue(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas_b))
            # folder bez DONE.json (paczka w toku) -> bez startu
            (folder / "DONE.json").unlink()
            self.assertFalse(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))


class TestBlokadaRelaya(BazaTestu):
    """Harmonogram co minute: drugi bieg tego samego pasa konczy sie od razu, dopoki trwa pierwszy."""

    def test_blokada_pasa(self):
        lane = self.korzen / "agent_0099"
        lane.mkdir()
        wywolania = []
        with mock.patch.object(relay, "KORZEN", self.korzen), \
                mock.patch.object(relay, "_main", lambda argv=None: wywolania.append(1) or 0):
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 1)
            self.assertFalse((lane / "relay.lock").exists())          # zwolniona po biegu
            zapisz(lane / "relay.lock", "12345")                       # inny bieg trwa
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 1)                         # bez drugiego biegu
            self.assertTrue((lane / "relay.lock").exists())            # cudzej blokady nie ruszamy
            self.assertEqual(relay.main(["--agent", "agent_0099", "--dry-run"]), 0)
            self.assertEqual(len(wywolania), 2)                         # dry-run nie patrzy na blokade
            stara = time.time() - 31 * 60
            os.utime(lane / "relay.lock", (stara, stara))               # martwa blokada: przejecie
            self.assertEqual(relay.main(["--agent", "agent_0099"]), 0)
            self.assertEqual(len(wywolania), 3)
            self.assertFalse((lane / "relay.lock").exists())


class TestCzekaj(BazaTestu):
    """Budzik agenta (czekaj.py): konczy sie, gdy wynik jest gotowy, i wylacza dzwonek przekaznika."""

    def setUp(self):
        super().setUp()
        import czekaj
        self.czekaj = czekaj
        self.tlo = []
        for cel, nazwa, wartosc in ((czekaj, "KORZEN", self.korzen), (czekaj, "PASY", self.cfg_plik),
                                    (czekaj, "CO_ILE_S", 0), (czekaj.eksport, "uruchom_w_tle", self.tlo.append)):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)
        # pas testowy nazywa sie "pas_kod"; czekaj() przyjmuje dowolna nazwe folderu pasa
        self.agent = "pas_kod"

    def test_wynik_bez_bramki(self):
        folder = self.wynik("ZAD-9_2026-11-26", {"id": "ZAD-9", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.czekaj.czekaj(self.agent, "ZAD-9", timeout_min=0.01), 0)
        self.assertTrue((folder / "POWIADOMIONY").is_file())
        self.assertTrue(any(str(c[2]).endswith("odbior.py") for c in self.tlo))
        # zgloszenie: zaczep notatek idzie, ale bez wpisu w _nowe.json
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(self.nowe(), [])
        self.assertEqual(len(self.wywolania()), 1)

    def test_brak_wyniku_timeout(self):
        self.assertEqual(self.czekaj.czekaj(self.agent, "ZAD-8", timeout_min=0.0005, spij=lambda s: time.sleep(0.01)), 3)

    def test_pas_z_bramka_czeka_na_auto(self):
        self.cfg["pasy"]["pas_kod"]["bramka"] = {"polecenia": []}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        folder = self.wynik("ZAD-7_2026-11-26", {"id": "ZAD-7", "status": "ok", "podsumowanie": "p"})
        kroki = []

        def spij(_s):
            kroki.append(1)
            if len(kroki) == 2:                      # automat "skonczyl" po dwoch obrotach petli
                zapisz(folder / "AUTO.json", json.dumps({"bramka": "zielona", "poziom": "A", "galaz": "gemini-ZAD-7"}))

        self.assertEqual(self.czekaj.czekaj(self.agent, "ZAD-7", timeout_min=1, spij=spij), 0)
        auto_starty = [c for c in self.tlo if str(c[2]).endswith("odbior_auto.py")]
        self.assertEqual(len(auto_starty), 1)       # automat uruchomiony od razu i tylko raz
        self.assertGreaterEqual(len(kroki), 2)
        self.assertTrue((folder / "POWIADOMIONY").is_file())


if __name__ == "__main__":
    unittest.main()
