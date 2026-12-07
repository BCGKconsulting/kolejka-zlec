"""Testy kolejnosci wykonawcow sterowanej przez wykonawcy.json.

Zero prawdziwych wywolan Claude CLI ani API: claude i sdk_run sa atrapami, czekaj.czekaj tez.
Korzysta z oprzyrzadowania TestSubskrypcjaWykonanie (kompozycja, zeby nie powtarzac jego testow).
"""
import contextlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_subskrypcja as ts  # noqa: E402
import wykonawcy  # noqa: E402
import zlec  # noqa: E402

LIMIT_TXT = "You've hit your weekly limit"


class TestKolejnoscWykonawcow(unittest.TestCase):
    AGENT = "agent_0027"

    def setUp(self):
        self.pom = ts.TestSubskrypcjaWykonanie("test_wylaczona_albo_bez_konta_pominieta_idzie_na_api")
        self.pom.setUp()
        self.addCleanup(self.pom.doCleanups)
        self.korzen = self.pom.korzen
        self.komunikaty = self.pom.komunikaty

    def ustaw(self, kolejnosc, sub_wlaczona=True, konto="A"):
        self.pom.ustaw_wykonawcow(sub_wlaczona=sub_wlaczona, konto=konto)
        plik = self.korzen / "_narzedzia" / "wykonawcy.json"
        cfg = json.loads(plik.read_text(encoding="utf-8"))
        cfg["kolejnosc"] = kolejnosc
        plik.write_text(json.dumps(cfg), encoding="utf-8")

    def paczka(self, id_):
        return self.korzen / self.AGENT / "input" / id_

    def wyniki(self, id_):
        return list((self.korzen / self.AGENT / "output").glob(f"{id_}_*"))

    @contextlib.contextmanager
    def atrapy(self, czekaj_kod=0, czekaj_fn=None, **opcje_claude):
        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=czekaj_fn, return_value=czekaj_kod) as cz, \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude", side_effect=self.pom.atrapa_claude(**opcje_claude)), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.pom.atrapa_sdk_ok()):
            yield cz

    def test_subskrypcja_pierwsza_wykonuje_paczke_bez_gotowa(self):
        self.ustaw(["subskrypcja", "antigravity", "api"])
        gotowa_przy_wywolaniu = []
        oryg = self.pom.atrapa_claude()

        def claude(cmd, **kw):
            gotowa_przy_wywolaniu.append((self.paczka("ZAD-801") / "GOTOWA").exists())
            return oryg(cmd, **kw)

        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=AssertionError("Antigravity nie wolno")), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude", side_effect=claude), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run") as sdk:
            kod = zlec.main([self.AGENT, "ZAD-801", "--cel", "Sub pierwsza"])
            sdk.assert_not_called()
        self.assertEqual(kod, 0)
        self.assertTrue(gotowa_przy_wywolaniu and not any(gotowa_przy_wywolaniu))
        self.assertFalse((self.paczka("ZAD-801") / "GOTOWA").exists())
        self.assertFalse((self.paczka("ZAD-801") / wykonawcy.ZNACZNIK_API).exists())
        self.assertEqual(len(self.wyniki("ZAD-801")), 1)
        self.assertTrue(
            any("wykonawca: subskrypcja A (opus), powod: pierwszy w kolejnosci" in k for k in self.komunikaty),
            self.komunikaty,
        )

    def test_subskrypcja_pierwsza_ale_niedostepna_paczka_idzie_do_antigravity(self):
        przypadki = {
            "ZAD-811": dict(sub_wlaczona=False),
            "ZAD-812": dict(auth_ok=False, auth_method="none"),
            "ZAD-813": dict(kod=1, is_error=True, result=LIMIT_TXT),
            "ZAD-814": dict(kod=1, is_error=True, result="inny blad CLI"),
        }
        for id_, opcje in przypadki.items():
            with self.subTest(id=id_):
                sub_wl = opcje.pop("sub_wlaczona", True)
                self.ustaw(["subskrypcja", "antigravity", "api"], sub_wlaczona=sub_wl)
                gotowa = self.paczka(id_) / "GOTOWA"
                stan = {}

                def czekaj_atrapa(agent, id2, timeout, nastepny=None, _g=gotowa, _s=stan):
                    _s["gotowa"] = _g.is_file()
                    _s["znacznik"] = (_g.parent / wykonawcy.ZNACZNIK_API).exists()
                    return 0

                with self.atrapy(czekaj_fn=czekaj_atrapa, **opcje) as cz:
                    self.assertEqual(zlec.main([self.AGENT, id_, "--cel", "Sub niedostepna"]), 0)
                cz.assert_called_once()
                self.assertTrue(stan["gotowa"])
                self.assertFalse(stan["znacznik"])
                self.assertTrue(gotowa.is_file())
                self.assertFalse((gotowa.parent / wykonawcy.ZNACZNIK_API).exists())
                self.assertEqual(self.wyniki(id_), [])
                self.assertEqual(len(self.pom.wywolania_sdk), 0)

    def test_po_kodzie_4_albo_5_z_antigravity_paczka_idzie_na_api(self):
        for id_, kod_ag, powod in (("ZAD-821", 4, "kolejka nie odbiera"),
                                   ("ZAD-822", 5, "wyczerpane limity Antigravity")):
            with self.subTest(kod=kod_ag):
                self.ustaw(["subskrypcja", "antigravity", "api"])
                with self.atrapy(czekaj_kod=kod_ag, auth_ok=False, auth_method="none"):
                    self.assertEqual(zlec.main([self.AGENT, id_, "--cel", "Po kodzie"]), 0)
                self.assertTrue((self.paczka(id_) / "GOTOWA").is_file())
                self.assertTrue(any(f"wykonawca: przejscie na api (powod: {powod})" in k for k in self.komunikaty))
        self.assertEqual(len(self.pom.wywolania_sdk), 2)

    def test_stara_kolejnosc_dziala_jak_przed_zmiana(self):
        self.ustaw(["antigravity", "subskrypcja", "api"])
        stan = {}

        def czekaj_atrapa(agent, id_, timeout, nastepny=None):
            stan["gotowa"] = (self.paczka("ZAD-831") / "GOTOWA").is_file()
            stan["claude"] = len(self.pom.wywolania_claude)
            return 4

        with self.atrapy(czekaj_fn=czekaj_atrapa):
            self.assertEqual(zlec.main([self.AGENT, "ZAD-831", "--cel", "Stara kolejnosc"]), 0)
        self.assertTrue(stan["gotowa"])
        self.assertEqual(stan["claude"], 0)
        self.assertTrue(
            any("wykonawca: subskrypcja A (opus), powod: kolejka nie odbiera" in k for k in self.komunikaty),
            self.komunikaty,
        )

    def test_wymuszona_subskrypcja(self):
        self.ustaw(["antigravity", "subskrypcja", "api"])
        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=AssertionError("Antigravity nie wolno")), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude", side_effect=self.pom.atrapa_claude()):
            kod = zlec.main([self.AGENT, "ZAD-841", "--cel", "Wymuszona", "--wykonawca", "subskrypcja"])
        self.assertEqual(kod, 0)
        self.assertFalse((self.paczka("ZAD-841") / "GOTOWA").exists())
        self.assertTrue(any("wykonawca: subskrypcja A (opus), powod: opcja --wykonawca subskrypcja" in k
                            for k in self.komunikaty), self.komunikaty)

        # subskrypcja wylaczona: odmowa bez skladania paczki
        self.ustaw(["subskrypcja", "antigravity", "api"], sub_wlaczona=False)
        self.assertEqual(zlec.main([self.AGENT, "ZAD-842", "--cel", "x", "--wykonawca", "subskrypcja"]), 2)
        self.assertFalse(self.paczka("ZAD-842").exists())
        # --bez-czekania nie dziala z subskrypcja
        self.ustaw(["subskrypcja", "antigravity", "api"])
        self.assertEqual(
            zlec.main([self.AGENT, "ZAD-843", "--cel", "x", "--wykonawca", "subskrypcja", "--bez-czekania"]), 2)
        self.assertFalse(self.paczka("ZAD-843").exists())

    def test_bez_czekania_z_subskrypcja_pierwsza_idzie_do_antigravity(self):
        self.ustaw(["subskrypcja", "antigravity", "api"])
        with self.atrapy() as cz:
            kod = zlec.main([self.AGENT, "ZAD-851", "--cel", "Bez czekania", "--bez-czekania"])
        self.assertEqual(kod, 0)
        cz.assert_not_called()
        self.assertEqual(self.pom.wywolania_claude, [])
        self.assertTrue((self.paczka("ZAD-851") / "GOTOWA").is_file())
        self.assertEqual(sum("--bez-czekania:" in k for k in self.komunikaty), 1)

    def test_nastepni_wykonawcy_i_przed_antigravity(self):
        cfg = wykonawcy.wczytaj_konfiguracje(korzen=self.korzen)
        self.assertEqual(cfg["kolejnosc"], ["subskrypcja", "antigravity", "api"])
        self.assertEqual(wykonawcy.przed_antigravity(cfg), [])        # subskrypcja domyslnie wylaczona
        cfg["wlaczone"]["subskrypcja"] = True
        self.assertEqual(wykonawcy.przed_antigravity(cfg), [])        # brak konta
        cfg["subskrypcja"]["konto"] = "A"
        self.assertEqual(wykonawcy.przed_antigravity(cfg), ["subskrypcja"])
        cfg["kolejnosc"] = ["antigravity", "subskrypcja", "api"]
        self.assertEqual(wykonawcy.przed_antigravity(cfg), [])
        self.assertEqual(wykonawcy.nastepni_wykonawcy(cfg, po="antigravity"), ["subskrypcja", "api"])
        self.assertEqual(wykonawcy.nastepni_wykonawcy(cfg, tryb="subskrypcja"), ["subskrypcja"])


if __name__ == "__main__":
    unittest.main()
