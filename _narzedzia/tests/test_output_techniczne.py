"""Testy pomijania folderow technicznych (nazwa od `_`) w output/."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pas import BazaTestu, zapisz  # noqa: E402
import odbior_auto  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import uzycie  # noqa: E402


class TestFolderyTechniczneOutput(BazaTestu):
    def test_odbior_pomija_techniczne_bez_done_starsze_niz_6h(self):
        limit_dir = self.wynik("_limit")
        arch_dir = self.wynik("_archiwum")
        stare = time.time() - 7 * 3600
        os.utime(limit_dir, (stare, stare))
        os.utime(arch_dir, (stare, stare))

        self.assertEqual(self.odbior(), 0)
        self.assertEqual(self.nowe(), [])
        self.assertEqual(self.wywolania(), [])
        self.assertFalse((self.pas / "_stan_odbioru.json").exists())

        paczka = self.wynik("ZAD-55_2026-12-01")
        os.utime(paczka, (stare, stare))
        self.assertEqual(self.odbior(), 0)
        nowe = self.nowe()
        self.assertEqual(len(nowe), 1)
        self.assertEqual(nowe[0]["folder"], "ZAD-55_2026-12-01")
        self.assertEqual(nowe[0]["task"], "ZAD-55")
        self.assertEqual(nowe[0]["status"], "zawieszona")
        self.assertEqual(self.stan()["zawieszone"], ["ZAD-55_2026-12-01"])

    def test_odbior_pomija_techniczne_z_done(self):
        self.wynik("_limit", {"id": "ZAD-1", "status": "ok", "podsumowanie": "p"})
        self.wynik("_archiwum", {"id": "ZAD-2", "status": "ok", "podsumowanie": "p"})
        self.wynik("ZAD-56_2026-12-02", {"id": "ZAD-56", "status": "ok", "podsumowanie": "ok"})

        self.assertEqual(self.odbior(), 0)
        self.assertEqual([w["folder"] for w in self.nowe()], ["ZAD-56_2026-12-02"])
        self.assertEqual(self.stan()["odebrane"], ["ZAD-56_2026-12-02"])
        self.assertEqual(len(self.wywolania()), 1)

    def test_odbior_zostawia_istniejacy_wpis_limit_w_zawieszone(self):
        zapisz(self.pas / "_stan_odbioru.json", json.dumps({"odebrane": [], "zawieszone": ["_limit"]}))
        limit_dir = self.wynik("_limit")
        stare = time.time() - 7 * 3600
        os.utime(limit_dir, (stare, stare))
        self.wynik("ZAD-57_2026-12-02", {"id": "ZAD-57", "status": "ok", "podsumowanie": "ok"})

        self.assertEqual(self.odbior(), 0)
        self.assertEqual(self.stan()["zawieszone"], ["_limit"])
        self.assertEqual(self.stan()["odebrane"], ["ZAD-57_2026-12-02"])
        self.assertEqual([w["folder"] for w in self.nowe()], ["ZAD-57_2026-12-02"])

    def test_odbior_auto_pomija_techniczne(self):
        self.wynik("_limit", {"id": "ZAD-1", "status": "ok", "podsumowanie": "p"})
        arch = self.wynik("_archiwum", {"id": "ZAD-2", "status": "ok", "podsumowanie": "p"})
        zapisz(arch / "ODBIOR.md", "przyjeta: tak\n")
        zapisz(self.pas / "output" / "_limit" / "ODBIOR.md", "przyjeta: tak\n")

        f_nowy = self.wynik("ZAD-60_2026-12-02", {"id": "ZAD-60", "status": "ok", "podsumowanie": "p"})
        f_od = self.wynik("ZAD-61_2026-12-02", {"id": "ZAD-61", "status": "ok", "podsumowanie": "p"})
        zapisz(f_od / "AUTO.json", json.dumps({"bramka": "zielona"}))
        zapisz(f_od / "ODBIOR.md", "przyjeta: tak\n")

        self.assertEqual(odbior_auto.znajdz_wyniki(self.pas), [f_nowy])
        self.assertEqual(odbior_auto.liczba_odebranych_z_kodem(self.pas, f_nowy), 1)

    def test_relay_pomija_techniczne_w_odbiorze_i_bramce(self):
        self.wynik("_limit", {"id": "ZAD-1", "status": "ok", "podsumowanie": "p"})
        self.wynik("_archiwum", {"id": "ZAD-2", "status": "ok", "podsumowanie": "p"})
        pas = {"zrodlo": "x", "galaz": "main", "bramka": {"polecenia": []}}

        with mock.patch.object(relay.eksport, "uruchom_w_tle") as tlo, \
                mock.patch.object(relay, "KORZEN", self.tmp / "inny_korzen"):
            self.assertFalse(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))
            self.assertFalse(relay.uruchom_bramke_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))
            tlo.assert_not_called()

            folder = self.wynik("ZAD-80_2026-12-02", {"id": "ZAD-80", "status": "ok", "podsumowanie": "p"})
            self.assertTrue(relay.uruchom_bramke_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))
            zapisz(folder / "AUTO.json", "{}")
            self.assertTrue(relay.uruchom_odbior_jesli_trzeba("pas_kod", self.pas, self.cfg_plik, False, pas=pas))
            self.assertEqual(tlo.call_count, 2)


class TestUzyciePomijaTechniczne(unittest.TestCase):
    def test_uzycie_pomija_techniczne(self):
        tmp = Path(tempfile.mkdtemp(prefix="uzycie_tech_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = tmp / "agent_0006" / "output"
        (out / "_limit").mkdir(parents=True)
        zapisz(out / "_archiwum" / "DONE.json", json.dumps({"model": "relay"}))
        zapisz(out / "_archiwum" / "AUTO.json", json.dumps({"bramka": "zielona", "powtorzone": ["x"]}))

        raport = uzycie.podsumuj(tmp)
        wiersz = next(l for l in raport.splitlines() if l.startswith("| agent_0006 |"))
        kolumny = [c.strip() for c in wiersz.strip("|").split("|")]
        # Pas | Rozmowy | Paczki | Wykonawcy | Wywolania | Wywolania 7d | W toku | Odmowy | Bramki zielone | ...
        self.assertEqual(kolumny[6], "0")
        self.assertEqual(kolumny[7], "0")
        self.assertEqual(kolumny[8], "0 (0)")

        (out / "ZAD-70_2026-12-02").mkdir()
        raport2 = uzycie.podsumuj(tmp)
        wiersz2 = next(l for l in raport2.splitlines() if l.startswith("| agent_0006 |"))
        kolumny2 = [c.strip() for c in wiersz2.strip("|").split("|")]
        self.assertEqual(kolumny2[6], "1")


if __name__ == "__main__":
    unittest.main()
