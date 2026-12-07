"""Testy uniwersalnego zlecania: Typ dokument w kazdym pasie, pole Siec, laczenie paczek."""
import json
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pas import RelayTestu, zapisz  # noqa: E402
import eksport  # noqa: E402
import relay_antigravity as relay  # noqa: E402

ODMOWA_SIEC_REPO = "Siec: tak tylko dla paczek bez repozytorium (Typ dokument); research zlec osobna paczka"


class TestUniwersalny(RelayTestu):
    """Testy zmian z PROJEKT.md w relay_antigravity.py i prompt_antigravity.md."""

    def ustaw_bez_repo(self, **pola):
        """Konfiguruje pas bez repozytorium (bez_repo: true, bez zrodlo)."""
        self.ustaw(**pola)
        self.pas_relay = {"bez_repo": True, **pola}
        self.cfg["pasy"][self.AGENT] = self.pas_relay
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))

    def paczki_wszystkich_rozmow(self):
        """Wydobywa listy ID paczek z polecen startowych niezaleznie od trybu (repo / dokument)."""
        wzor = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]*) \((?:work in prace|document package)")
        return [wzor.findall(r["tekst"]) for r in self.rozmowy]

    def test_dokument_w_pasie_z_repo(self):
        self.ustaw()
        self.paczka("ZAD-1", Typ="dokument")
        self.paczka("ZAD-2", Typ="dokument", Baza=self.hash1)
        self.paczka("ZAD-3", Typ="dokument", Porownaj=self.hash1)
        self.paczka("ZAD-4", Typ="kod")
        self.paczka("ZAD-5", Typ="recenzja")

        op1 = relay.opis_paczki(self.lane, "ZAD-1", "gemini-4-neon-high", self.pas_relay)
        self.assertEqual(op1["typ"], "dokument")
        self.assertIs(op1["repo"], False)
        self.assertIsNone(op1["baza"])
        self.assertIsNone(op1["porownaj"])
        self.assertEqual(op1["baza_z"], "bez repozytorium")
        self.assertIs(op1["siec"], False)

        op2 = relay.opis_paczki(self.lane, "ZAD-2", "gemini-4-neon-high", self.pas_relay)
        self.assertIn("odmowa", op2)
        self.assertIn("Baza", op2["odmowa"])

        op3 = relay.opis_paczki(self.lane, "ZAD-3", "gemini-4-neon-high", self.pas_relay)
        self.assertIn("odmowa", op3)
        self.assertIn("Porownaj", op3["odmowa"])

        op4 = relay.opis_paczki(self.lane, "ZAD-4", "gemini-4-neon-high", self.pas_relay)
        self.assertIs(op4["repo"], True)
        self.assertIs(op4["siec"], False)

        op5 = relay.opis_paczki(self.lane, "ZAD-5", "gemini-4-neon-high", self.pas_relay)
        self.assertIs(op5["repo"], True)
        self.assertIs(op5["siec"], False)

    def test_pole_siec_w_pasie_z_repo_i_bez_repo(self):
        self.ustaw()
        self.paczka("ZAD-1", Typ="dokument", **{"Sieć": "tak"})
        self.paczka("ZAD-2", Typ="dokument", Siec="TAK")
        self.paczka("ZAD-3", Typ="dokument", **{"Sieć": "Nie"})
        self.paczka("ZAD-4", Typ="dokument")
        self.paczka("ZAD-5", Typ="dokument", **{"Sieć": "moze"})
        self.paczka("ZAD-6", Typ="kod", **{"Sieć": "tak"})
        self.paczka("ZAD-7", Typ="recenzja", Siec="tak")
        self.paczka("ZAD-8", Typ="kod", Siec="nie")

        for pid in ("ZAD-1", "ZAD-2"):
            op = relay.opis_paczki(self.lane, pid, "gemini-4-neon-high", self.pas_relay)
            self.assertNotIn("odmowa", op, pid)
            self.assertIs(op["repo"], False)
            self.assertIs(op["siec"], True)

        for pid in ("ZAD-3", "ZAD-4"):
            op = relay.opis_paczki(self.lane, pid, "gemini-4-neon-high", self.pas_relay)
            self.assertIs(op["repo"], False)
            self.assertIs(op["siec"], False)

        op5 = relay.opis_paczki(self.lane, "ZAD-5", "gemini-4-neon-high", self.pas_relay)
        self.assertIn("odmowa", op5)
        self.assertIn("Siec", op5["odmowa"])

        for pid in ("ZAD-6", "ZAD-7"):
            op = relay.opis_paczki(self.lane, pid, "gemini-4-neon-high", self.pas_relay)
            self.assertEqual(op, {"odmowa": ODMOWA_SIEC_REPO}, pid)

        op8 = relay.opis_paczki(self.lane, "ZAD-8", "gemini-4-neon-high", self.pas_relay)
        self.assertIs(op8["repo"], True)
        self.assertIs(op8["siec"], False)

        # pas bez repozytorium: dokument i recenzja z siecia sa przyjmowane
        self.ustaw_bez_repo()
        self.paczka("DOC-1", Typ="dokument", **{"Sieć": "tak"})
        self.paczka("DOC-2", Typ="recenzja", Siec="tak")
        self.paczka("DOC-3", **{"Sieć": "nie"})                    # domyslny Typ: dokument
        self.paczka("DOC-4", **{"Sieć": "yes"})                    # zla wartosc -> odmowa
        self.paczka("DOC-5", Typ="kod")                            # kod w pasie bez repo -> odmowa

        for pid, typ in (("DOC-1", "dokument"), ("DOC-2", "recenzja")):
            op = relay.opis_paczki(self.lane, pid, "gemini-4-neon-high", self.pas_relay)
            self.assertEqual((op["typ"], op["repo"], op["siec"], op["baza"]), (typ, False, True, None))

        op_d3 = relay.opis_paczki(self.lane, "DOC-3", "gemini-4-neon-high", self.pas_relay)
        self.assertEqual((op_d3["typ"], op_d3["repo"], op_d3["siec"]), ("dokument", False, False))
        self.assertIn("odmowa", relay.opis_paczki(self.lane, "DOC-4", "gemini-4-neon-high", self.pas_relay))
        self.assertIn("odmowa", relay.opis_paczki(self.lane, "DOC-5", "gemini-4-neon-high", self.pas_relay))

    def test_klucz_rozdziela_siec(self):
        op_bez = {"model": "gemini-4-neon-high", "baza": None, "porownaj": None,
                  "typ": "dokument", "repo": False, "siec": False}
        op_siec = {**op_bez, "siec": True}
        self.assertNotEqual(relay.klucz(op_bez), relay.klucz(op_siec))
        self.assertEqual(relay.klucz(op_siec), relay.klucz(dict(op_siec)))

        # w biegu z rownolegle=1 paczka z siecia i bez sieci nie trafiaja do jednej rozmowy
        self.ustaw(rownolegle=1)
        self.paczka("ZAD-1", Typ="dokument", Siec="tak")
        self.paczka("ZAD-2", Typ="dokument", Siec="nie")
        self.paczka("ZAD-3", Typ="dokument", Siec="tak")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_wszystkich_rozmow(), [["ZAD-1", "ZAD-3"]])

    def test_przygotuj_paczke_bez_kopii_dla_dokumentu_w_pasie_z_repo(self):
        self.ustaw(moduly=["web/node_modules"], testy={"katalog": "web"})
        op = {"model": "gemini-4-neon-high", "typ": "dokument", "baza": None, "porownaj": None,
              "baza_z": "bez repozytorium", "repo": False, "siec": True}
        with mock.patch.object(relay, "zbuduj_kopie") as zbuduj, \
                mock.patch.object(eksport, "wzorzec_testow") as wzorzec:
            self.assertTrue(relay.przygotuj_paczke(self.AGENT, self.lane, self.pas_relay, "ZAD-1", op))
            zbuduj.assert_not_called()
            wzorzec.assert_not_called()
        self.assertFalse((self.lane / "prace" / "ZAD-1").exists())

    def test_tekst_promptu_trzy_warianty_ascii_i_zgodnosc_bez_repo(self):
        self.ustaw()
        opisy = {
            "ZAD-1": {"repo": True, "siec": False},
            "ZAD-2": {"repo": False, "siec": False},
            "ZAD-3": {"repo": False, "siec": True},
        }
        t = relay.tekst_promptu(self.AGENT, ["ZAD-1", "ZAD-2", "ZAD-3"], "gemini-4-neon-high", opisy=opisy)
        self.assertTrue(t.isascii())
        self.assertNotIn("\n", t)
        self.assertNotIn("\r", t)
        self.assertIn("ZAD-1 (work in prace\\ZAD-1\\repo)", t)
        self.assertIn("ZAD-2 (document package, no repository: use input\\ZAD-2\\ only)", t)
        self.assertIn("ZAD-3 (document package, no repository: use input\\ZAD-3\\ only; web research allowed)", t)

        # zgodnosc wsteczna ze starym parametrem bez_repo
        t_bez = relay.tekst_promptu(self.AGENT, ["ZAD-9"], "gemini-4-neon-high", bez_repo=True)
        self.assertTrue(t_bez.isascii() and "\n" not in t_bez)
        self.assertIn("ZAD-9 (document package, no repository: use input\\ZAD-9\\ only)", t_bez)
        self.assertNotIn("web research allowed", t_bez)

        t_repo = relay.tekst_promptu(self.AGENT, ["ZAD-9"], "gemini-4-neon-high", bez_repo=False)
        self.assertIn("ZAD-9 (work in prace\\ZAD-9\\repo)", t_repo)

    def test_main_dokument_z_siecia_w_pasie_z_repo(self):
        self.ustaw(rownolegle=2)
        self.paczka("ZAD-1", Typ="dokument", **{"Sieć": "tak"})
        self.paczka("ZAD-2", Typ="kod", **{"Sieć": "tak"})        # odmowa relaya
        self.assertEqual(self.relay(), 0)

        self.assertEqual(len(self.rozmowy), 1)
        tekst = self.rozmowy[0]["tekst"]
        self.assertTrue(tekst.isascii() and "\n" not in tekst)
        self.assertIn("ZAD-1 (document package, no repository: use input\\ZAD-1\\ only; web research allowed)", tekst)
        self.assertFalse((self.lane / "prace" / "ZAD-1").exists())

        stan = json.loads((self.lane / f"relay_stan_{self.AGENT}.json").read_text(encoding="utf-8"))
        info = next(iter(stan["_rozmowy"].values()))
        self.assertEqual(info["paczki"], ["ZAD-1"])
        self.assertEqual(info["typ"], "dokument")
        self.assertIsNone(info["baza"])
        self.assertIs(info["siec"], True)

        log = (self.korzen / "_logi" / f"relay_{self.AGENT}.log").read_text(encoding="utf-8")
        self.assertIn("rozmowa wyzwolona (gemini-4-neon-high, dokument, baza -, siec) dla: ZAD-1", log)

        # ZAD-2 odmowiona z dokladnym komunikatem
        self.assertEqual(self.done("ZAD-2")["status"], "blokada")
        self.assertIn(ODMOWA_SIEC_REPO, self.raport("ZAD-2"))

    def test_main_pas_bez_repo_recenzja_z_siecia_i_bez(self):
        self.ustaw_bez_repo(rownolegle=2)
        self.paczka("ZAD-1", Typ="recenzja", **{"Sieć": "tak"})
        self.paczka("ZAD-2", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 2)
        self.assertIn(
            "ZAD-1 (document package, no repository: use input\\ZAD-1\\ only; web research allowed)",
            self.rozmowy[0]["tekst"],
        )
        self.assertIn("ZAD-2 (document package, no repository: use input\\ZAD-2\\ only)", self.rozmowy[1]["tekst"])
        self.assertNotIn("web research allowed", self.rozmowy[1]["tekst"])
        stan = json.loads((self.lane / f"relay_stan_{self.AGENT}.json").read_text(encoding="utf-8"))
        wartosci = list(stan["_rozmowy"].values())
        self.assertEqual([(w["paczki"], w["typ"], w["siec"]) for w in wartosci], [
            (["ZAD-1"], "recenzja", True),
            (["ZAD-2"], "dokument", False),
        ])
        log = (self.korzen / "_logi" / f"relay_{self.AGENT}.log").read_text(encoding="utf-8")
        self.assertIn("rozmowa wyzwolona (gemini-4-neon-high, recenzja, baza -, siec) dla: ZAD-1", log)
        self.assertIn("rozmowa wyzwolona (gemini-4-neon-high, dokument, baza -) dla: ZAD-2", log)

    def test_wygenerowana_instrukcja_siec_i_dokument(self):
        self.ustaw()
        relay.tekst_promptu(self.AGENT, ["ZAD-1"], "gemini-4-neon-high")
        instr = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        self.assertIn("## Sieć (research w internecie)", instr)
        self.assertIn("web research allowed", instr)
        self.assertNotIn("chyba że paczka wprost o to prosi", instr)
        self.assertIn("document package", instr)
        self.assertIn("Źródła", instr)

    def test_laczenie_3_wolne_miejsca_3_paczki(self):
        # 3 wolne miejsca i 3 gotowe paczki o tym samym kluczu -> 3 rozmowy po jednej paczce
        self.ustaw(rownolegle=3)
        self.paczka("ZAD-1", Model="neon-high")
        self.paczka("ZAD-2", Model="neon-high")
        self.paczka("ZAD-3", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"], ["ZAD-2"], ["ZAD-3"]])

    def test_laczenie_1_wolne_miejsce_3_paczki(self):
        # 1 wolne miejsce i 3 gotowe paczki o tym samym kluczu -> 1 rozmowa z 2 paczkami
        self.ustaw(rownolegle=1)
        self.paczka("ZAD-A", Model="neon-high")
        self.paczka("ZAD-B", Model="neon-high")
        self.paczka("ZAD-C", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-A", "ZAD-B"]])

    def test_laczenie_3_wolne_miejsca_4_paczki(self):
        # 3 wolne miejsca i 4 gotowe paczki o tym samym kluczu -> 3 rozmowy (2 + 1 + 1)
        self.ustaw(rownolegle=3)
        for n in range(1, 5):
            self.paczka(f"ZAD-P{n}", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(
            self.paczki_wszystkich_rozmow(),
            [["ZAD-P1", "ZAD-P2"], ["ZAD-P3"], ["ZAD-P4"]],
        )


if __name__ == "__main__":
    unittest.main()
