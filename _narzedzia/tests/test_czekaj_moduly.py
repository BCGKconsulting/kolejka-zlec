"""Testy czekania relaya na moduly: pas z testami, a moduly (node_modules) chwilowo niedostepne."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pas import RelayTestu  # noqa: E402
import eksport  # noqa: E402
import relay_antigravity as relay  # noqa: E402

MODUL = "web/node_modules"
POLECENIA = [{"opis": "Testy", "katalog": ".", "polecenie": "python -m unittest", "zakres": "calosc"}]
LOG_CZEKA = "ZAD-1 czeka: moduly niedostepne (web/node_modules: brak)"
LOG_LIMIT = "ZAD-1: moduly niedostepne od 30 min, start bez testow"


class TestCzekajModuly(RelayTestu):
    """przygotuj_paczke: nie startuje paczki z kodem bez testow, gdy pas ma testy i moduly, a moduly znikly."""

    def setUp(self):
        super().setUp()
        self.stany_modulow = {MODUL: "brak"}
        for nazwa, atrapa in (("zapewnij_moduly", lambda *_a, **_k: dict(self.stany_modulow)),
                              ("uruchom_w_tle", mock.Mock())):
            p = mock.patch.object(eksport, nazwa, atrapa)
            p.start()
            self.addCleanup(p.stop)

    def ustaw_z_testami(self, **pola):
        self.ustaw(rownolegle=2, **{"moduly": [MODUL], "testy": {"polecenia": POLECENIA}, **pola})

    def _log(self):
        plik = self.korzen / "_logi" / f"relay_{self.AGENT}.log"
        return plik.read_text(encoding="utf-8") if plik.is_file() else ""

    def _plik_stanu(self):
        return self.lane / f"relay_stan_{self.AGENT}.json"

    def _stan(self):
        return json.loads(self._plik_stanu().read_text(encoding="utf-8"))

    def _czeka_od(self, id_, sekund_temu):
        """Cofa w stanie relaya czas pierwszej odmowy dla paczki (zamiast czekac naprawde)."""
        stan = self._stan()
        stan["_czeka_moduly"][id_] = time.time() - sekund_temu
        self._plik_stanu().write_text(json.dumps(stan), encoding="utf-8")

    def test_moduly_niedostepne_brak_startu_jeden_wpis_w_logu_i_stanie(self):
        self.ustaw_z_testami()
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self._log().count(LOG_CZEKA), 1)
        pierwsza = self._stan()["_czeka_moduly"]["ZAD-1"]
        self.assertIsInstance(pierwsza, float)
        self.assertFalse(self.baza("ZAD-1")["testy_dostepne"])

        # nastepny bieg: dalej czeka, bez drugiego wpisu w logu i bez zmiany czasu pierwszej odmowy
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self._log().count(LOG_CZEKA), 1)
        self.assertEqual(self._stan()["_czeka_moduly"]["ZAD-1"], pierwsza)
        self.assertNotIn("ZAD-1", self._stan())                 # paczka nie zostala wyzwolona

    def test_czeka_tez_gdy_skonfigurowano_tylko_katalog_testow(self):
        self.ustaw_z_testami(testy={"katalog": "web"})
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self._log().count(LOG_CZEKA), 1)
        self.assertIn("ZAD-1", self._stan()["_czeka_moduly"])

    def test_moduly_wracaja_w_nastepnym_biegu_start_z_testami_i_wpis_usuniety(self):
        self.ustaw_z_testami()
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertIn("ZAD-1", self._stan()["_czeka_moduly"])

        self.stany_modulow = {MODUL: "skopiowano"}
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.assertTrue(self.baza("ZAD-1")["testy_dostepne"])
        self.assertNotIn("ZAD-1", self._stan()["_czeka_moduly"])
        self.assertIn("ZAD-1", self._stan())                    # wyzwolona
        self.assertNotIn(LOG_LIMIT, self._log())

    def test_po_30_min_bez_modulow_start_bez_testow_z_wpisem_w_logu(self):
        self.ustaw_z_testami()
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 0)

        self._czeka_od("ZAD-1", relay.CZEKAJ_NA_MODULY_S - 60)  # 29 min: jeszcze czeka
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertNotIn(LOG_LIMIT, self._log())

        self._czeka_od("ZAD-1", relay.CZEKAJ_NA_MODULY_S + 5)   # ponad 30 min: start mimo braku modulow
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.assertEqual(self._log().count(LOG_LIMIT), 1)
        self.assertEqual(self._log().count(LOG_CZEKA), 1)
        self.assertFalse(self.baza("ZAD-1")["testy_dostepne"])
        self.assertNotIn("ZAD-1", self._stan()["_czeka_moduly"])
        self.assertIn("ZAD-1", self._stan())

    def test_limit_to_30_minut(self):
        self.assertEqual(relay.CZEKAJ_NA_MODULY_S, 30 * 60)

    def test_pas_bez_testow_startuje_jak_dotad(self):
        self.ustaw(rownolegle=2, moduly=[MODUL])                 # moduly sa, testow brak
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.assertNotIn("czeka: moduly", self._log())
        self.assertNotIn("_czeka_moduly", self._stan())

    def test_pas_bez_modulow_startuje_jak_dotad(self):
        self.ustaw(rownolegle=2, testy={"polecenia": POLECENIA})  # testy sa, modulow brak
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.assertTrue(self.baza("ZAD-1")["testy_dostepne"])
        self.assertNotIn("czeka: moduly", self._log())
        self.assertNotIn("_czeka_moduly", self._stan())

    def test_paczka_dokumentowa_startuje_jak_dotad(self):
        self.ustaw_z_testami()
        self.paczka("ZAD-1", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-1 (document package, no repository", self.rozmowy[0]["tekst"])
        self.assertFalse((self.lane / "prace" / "ZAD-1").exists())
        self.assertNotIn("czeka: moduly", self._log())
        self.assertNotIn("_czeka_moduly", self._stan())

    def test_przygotuj_paczke_bez_stanu_nie_czeka(self):
        self.ustaw_z_testami()
        self.paczka("ZAD-1")
        op = relay.opis_paczki(self.lane, "ZAD-1", "gemini-4-neon-high", self.pas_relay)
        stan = {}
        self.assertFalse(relay.przygotuj_paczke(self.AGENT, self.lane, self.pas_relay, "ZAD-1", op, stan=stan))
        self.assertIn("ZAD-1", stan["_czeka_moduly"])
        # bez stanu nie ma gdzie liczyc limitu: start jak dotad
        self.assertTrue(relay.przygotuj_paczke(self.AGENT, self.lane, self.pas_relay, "ZAD-1", op))


if __name__ == "__main__":
    unittest.main()
