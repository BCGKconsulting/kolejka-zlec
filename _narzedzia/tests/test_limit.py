"""Testy obslugi wyczerpanych limitow pul w Antigravity."""
import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pas import BazaTestu, RelayTestu, zapisz  # noqa: E402
import czekaj  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import zlec  # noqa: E402


class TestRozpoznanieLimitu(unittest.TestCase):
    """Punkt 2: wykrywanie wzorca limitu, rodzaju, resetu i puli w bajtach <conv>.db."""

    def setUp(self):
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="limit_rozp_"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def _zapisz_db(self, nazwa, bajty, mtime):
        plik = self.tmp / nazwa
        plik.write_bytes(bajty)
        os.utime(plik, (mtime, mtime))
        return plik

    def test_5h_i_reset_godziny_minuty(self):
        mtime = datetime(2026, 11, 27, 12, 0, 0).timestamp()
        plik = self._zapisz_db(
            "c1.db",
            b"\x00\x01\x02RESOURCE_EXHAUSTED: 5-hour quota exceeded, try again in 2 hours, 15 minutes.\xff\x00",
            mtime,
        )
        wyn = relay.rozpoznaj_limit(plik, model="gemini-4-neon-high")
        self.assertIsNotNone(wyn)
        self.assertEqual(wyn["pula"], "gemini")
        self.assertEqual(wyn["rodzaj"], "5h")
        self.assertEqual(wyn["reset"], "2026-11-27T14:15:00")
        self.assertIn("RESOURCE_EXHAUSTED", wyn["probka"])
        self.assertNotIn("\x00", wyn["probka"])

    def test_tygodniowy_i_minuty_i_pula_claude(self):
        mtime = datetime(2026, 11, 27, 10, 10, 0).timestamp()
        plik = self._zapisz_db(
            "c2.db",
            b"prefix\x00Baseline model quota reached: weekly limit, retry in 50 hours\x00suffix",
            mtime,
        )
        wyn = relay.rozpoznaj_limit(plik, model="claude-sonnet-5-5-high")
        self.assertEqual(wyn["pula"], "claude")
        self.assertEqual(wyn["rodzaj"], "tydzien")
        self.assertEqual(wyn["reset"], "2026-11-29T12:10:00")

    def test_warianty_5h_i_reset_iso(self):
        mtime = datetime(2026, 11, 27, 10, 0, 0).timestamp()
        for fraza in (b"five hour", b"5 hour", b"5h"):
            with self.subTest(fraza=fraza):
                plik = self._zapisz_db(
                    f"c_{fraza.decode().replace(' ', '_')}.db",
                    b"RESOURCE_EXHAUSTED (" + fraza + b") resets at 2026-11-27T12:30:00+01:00",
                    mtime,
                )
                wyn = relay.rozpoznaj_limit(plik, model="gemini-4-neon-medium")
                self.assertEqual(wyn["rodzaj"], "5h")
                self.assertEqual(wyn["reset"], "2026-11-27T12:30:00+01:00")

    def test_bez_czasu_i_ostatnie_trafienie(self):
        mtime = datetime(2026, 11, 27, 12, 0, 0).timestamp()
        dane = (
            b"stare: Individual quota 5-hour in 1 hour"
            + b"x" * 500
            + b"nowe: HTTP 429 Baseline model quota reached without timestamp"
        )
        plik = self._zapisz_db("c3.db", dane, mtime)
        wyn = relay.rozpoznaj_limit(plik, model="gemini-4-neon-high")
        self.assertEqual(wyn["rodzaj"], "nieznany")
        self.assertIsNone(wyn["reset"])
        self.assertIn("429", wyn["probka"])
        self.assertNotIn("stare:", wyn["probka"])

    def test_brak_wzorca_i_liczba_zawierajaca_429(self):
        mtime = datetime(2026, 11, 27, 12, 0, 0).timestamp()
        plik = self._zapisz_db("c4.db", b"zwykla rozmowa numer 14290 bez zadnego bledu", mtime)
        self.assertIsNone(relay.rozpoznaj_limit(plik, model="gemini-4-neon-high"))


class TestRelayLimit(RelayTestu):
    """Punkty 1, 3, 4, 5, 6: postoj, pule.json, przelaczenie, obie wyczerpane, wygasniecie."""

    def _utworz_db(self, conv, bajty, wiek_s):
        db_dir = relay.ROZMOWY_DB
        db_dir.mkdir(parents=True, exist_ok=True)
        plik = db_dir / f"{conv}.db"
        plik.write_bytes(bajty)
        t = time.time() - wiek_s
        os.utime(plik, (t, t))
        return plik, t

    def _stan_relaya(self):
        return json.loads((self.lane / f"relay_stan_{self.AGENT}.json").read_text(encoding="utf-8"))

    def _log_relaya(self):
        plik = self.korzen / "_logi" / f"relay_{self.AGENT}.log"
        return plik.read_text(encoding="utf-8") if plik.is_file() else ""

    def test_swieze_db_z_quota_nie_jest_limitem(self):
        self.ustaw()
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        conv = next(iter(self._stan_relaya()["_rozmowy"]))
        (self.lane / "output" / "ZAD-1_2026-11-27").mkdir()
        self._utworz_db(conv, b"RESOURCE_EXHAUSTED quota 5-hour", wiek_s=60)

        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertFalse((self.korzen / "_logi" / "pule.json").exists())
        self.assertTrue((self.lane / "output" / "ZAD-1_2026-11-27").is_dir())
        self.assertFalse((self.lane / "output" / "_limit").exists())

    def test_postoj_bez_sladu_limitu_loguje_raz(self):
        self.ustaw()
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        conv = next(iter(self._stan_relaya()["_rozmowy"]))
        (self.lane / "output" / "ZAD-1_2026-11-27").mkdir()
        self._utworz_db(conv, b"zwykla praca bez zadnych bledow", wiek_s=relay.POSTOJ_S + 120)

        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.relay(), 0)
        log = self._log_relaya()
        self.assertEqual(log.count(f"rozmowa {conv} stoi od "), 1)
        self.assertIn("bez sladu limitu", log)
        self.assertFalse((self.korzen / "_logi" / "pule.json").exists())
        self.assertEqual(len(self.rozmowy), 1)

    def test_postoj_bez_pliku_db_po_postoj_s_loguje_raz(self):
        self.ustaw()
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        stan = self._stan_relaya()
        conv = next(iter(stan["_rozmowy"]))
        stan["_rozmowy"][conv]["start"] = time.time() - relay.POSTOJ_S - 90
        (self.lane / f"relay_stan_{self.AGENT}.json").write_text(json.dumps(stan), encoding="utf-8")

        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.relay(), 0)
        log = self._log_relaya()
        self.assertEqual(log.count(f"rozmowa {conv} stoi od "), 1)
        self.assertIn("bez sladu limitu", log)

    def test_limit_gemini_przenosi_folder_i_przelacza_na_claude(self):
        self.ustaw()
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy[0]["model"], "gemini-4-neon-high")
        stan = self._stan_relaya()
        conv = next(iter(stan["_rozmowy"]))
        wyn_dir = self.lane / "output" / "ZAD-1_2026-11-27"
        wyn_dir.mkdir()
        zapisz(wyn_dir / "notatka.txt", "dowod\n")
        _, mtime = self._utworz_db(
            conv,
            b"RESOURCE_EXHAUSTED: 5-hour quota reached, try again in 2 hours, 15 minutes",
            wiek_s=relay.POSTOJ_S + 60,
        )

        # krok 1: sprawdz_postoje przenosi folder, zapisuje LIMIT.json i pule.json, przywraca paczke do gotowe()
        teraz = time.time()
        self.assertTrue(relay.sprawdz_postoje(self.AGENT, self.lane, stan, teraz))
        (self.lane / f"relay_stan_{self.AGENT}.json").write_text(json.dumps(stan), encoding="utf-8")

        self.assertFalse(wyn_dir.exists())
        kat_limitu = list((self.lane / "output" / "_limit").glob("ZAD-1_2026-11-27_*"))
        self.assertEqual(len(kat_limitu), 1)
        self.assertTrue((kat_limitu[0] / "notatka.txt").is_file())
        limit_json = json.loads((kat_limitu[0] / "LIMIT.json").read_text(encoding="utf-8"))
        self.assertEqual(limit_json["pula"], "gemini")
        self.assertEqual(limit_json["rodzaj"], "5h")
        oczek_reset = (datetime.fromtimestamp(mtime) + timedelta(hours=2, minutes=15)).isoformat(timespec="seconds")
        self.assertEqual(limit_json["reset"], oczek_reset)
        self.assertEqual(limit_json["rozmowa"], conv)
        self.assertIn("RESOURCE_EXHAUSTED", limit_json["probka"])

        pule = json.loads((self.korzen / "_logi" / "pule.json").read_text(encoding="utf-8"))
        self.assertEqual(pule["gemini"]["rodzaj"], "5h")
        self.assertEqual(pule["gemini"]["reset"], oczek_reset)
        self.assertEqual(pule["gemini"]["do"], oczek_reset)
        self.assertEqual(pule["gemini"]["pas"], self.AGENT)
        self.assertEqual(pule["gemini"]["rozmowa"], conv)

        self.assertNotIn("ZAD-1", stan)
        self.assertIs(stan["_rozmowy"][conv]["limit"], True)
        self.assertEqual(relay.gotowe(self.lane), ["ZAD-1"])
        self.assertEqual(relay.w_toku(self.lane, stan, teraz), [])
        self.assertIn(
            f"limit puli gemini (5h, reset {oczek_reset}) w rozmowie {conv}; paczki ZAD-1 wracaja do kolejki",
            self._log_relaya(),
        )

        # krok 2: nastepny bieg startuje paczke na puli zastepczej claude-sonnet-5-5-high i loguje zuzycie
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 2)
        self.assertEqual(self.rozmowy[1]["model"], "claude-sonnet-5-5-high")
        self.assertIn("In DONE.json set the field model to: claude-sonnet-5-5-high", self.rozmowy[1]["tekst"])
        stan2 = self._stan_relaya()
        conv2 = [k for k in stan2["_rozmowy"] if k != conv][0]
        self.assertIs(stan2["_rozmowy"][conv2].get("zastepczy"), True)
        self.assertIn(
            f"pula gemini wyczerpana do {oczek_reset}; ZAD-1 idzie na claude-sonnet-5-5-high",
            self._log_relaya(),
        )
        # zapisz_zuzycie zalogowalo tez rozmowe z limitem
        pula_log = (self.korzen / "_logi" / f"pula_{self.AGENT}.log").read_text(encoding="utf-8")
        self.assertIn(conv, pula_log)

    def test_limit_bez_czasu_ustawia_do_plus_30_min(self):
        self.ustaw()
        self.paczka("ZAD-1", Model="sonnet")
        self.assertEqual(self.relay(), 0)
        stan = self._stan_relaya()
        conv = next(iter(stan["_rozmowy"]))
        self._utworz_db(conv, b"Resource has been exhausted (e.g. check quota).", wiek_s=relay.POSTOJ_S + 30)

        teraz = time.time()
        self.assertTrue(relay.sprawdz_postoje(self.AGENT, self.lane, stan, teraz))
        pule = json.loads((self.korzen / "_logi" / "pule.json").read_text(encoding="utf-8"))
        self.assertIsNone(pule["claude"]["reset"])
        oczek_do = (datetime.fromtimestamp(teraz) + timedelta(seconds=relay.PONOW_PULE_S)).isoformat(
            timespec="seconds"
        )
        self.assertEqual(pule["claude"]["do"], oczek_do)

        # przelaczenie z wyczerpanego Claude na zastepczy Gemini
        (self.lane / f"relay_stan_{self.AGENT}.json").write_text(json.dumps(stan), encoding="utf-8")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 2)
        self.assertEqual(self.rozmowy[1]["model"], "gemini-4-neon-high")

    def test_obie_pule_wyczerpane_zapisuje_done_limit_i_raport(self):
        self.ustaw()
        teraz = datetime.now()
        do_g = (teraz + timedelta(hours=2)).isoformat(timespec="seconds")
        do_c = (teraz + timedelta(minutes=30)).isoformat(timespec="seconds")
        zapisz(
            self.korzen / "_logi" / "pule.json",
            json.dumps({
                "gemini": {
                    "wyczerpana": teraz.isoformat(timespec="seconds"),
                    "rodzaj": "5h",
                    "reset": do_g,
                    "do": do_g,
                    "probka": "RESOURCE_EXHAUSTED 5-hour",
                    "pas": self.AGENT,
                    "rozmowa": "c-g",
                },
                "claude": {
                    "wyczerpana": teraz.isoformat(timespec="seconds"),
                    "rodzaj": "tydzien",
                    "reset": None,
                    "do": do_c,
                    "probka": "weekly quota",
                    "pas": self.AGENT,
                    "rozmowa": "c-c",
                },
            }),
        )
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertFalse((self.lane / "prace").exists())

        d = self.done("ZAD-1")
        self.assertEqual((d["id"], d["status"], d["model"], d["baza"]), ("ZAD-1", "limit", "relay", None))
        self.assertEqual(d["limit"]["gemini"], {"rodzaj": "5h", "reset": do_g, "do": do_g})
        self.assertEqual(d["limit"]["claude"], {"rodzaj": "tydzien", "reset": None, "do": do_c})

        rap = self.raport("ZAD-1")
        self.assertIn("Pula Gemini", rap)
        self.assertIn("Pula Claude", rap)
        self.assertIn(do_g, rap)
        self.assertIn(f"nieznany; kolejka sprawdzi ponownie o {do_c}", rap)
        self.assertIn(
            "Paczka nie została wykonana. Zleć ją ponownie przez zlec.py pod nowym ID (inny wykonawca albo po resecie) "
            "albo zrób ją sama we własnej sesji.",
            rap,
        )

    def test_wygasniecie_puli_po_czasie_do(self):
        self.ustaw()
        przeszlosc = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds")
        zapisz(
            self.korzen / "_logi" / "pule.json",
            json.dumps({
                "gemini": {
                    "wyczerpana": przeszlosc,
                    "rodzaj": "5h",
                    "reset": przeszlosc,
                    "do": przeszlosc,
                    "probka": "quota",
                    "pas": self.AGENT,
                    "rozmowa": "c-old",
                },
            }),
        )
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self.rozmowy[0]["model"], "gemini-4-neon-high")
        stan = self._stan_relaya()
        info = next(iter(stan["_rozmowy"].values()))
        self.assertNotIn("zastepczy", info)

    def test_blad_odczytu_i_zapisu_pule_json_nie_zatrzymuje_kolejki(self):
        self.ustaw()
        # zepsuty JSON przy odczycie
        zapisz(self.korzen / "_logi" / "pule.json", "{uszkodzony")
        self.paczka("ZAD-1", Model="neon-high")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        # katalog w miejscu pule.json -> OSError przy zapisie nie zatrzymuje
        (self.korzen / "_logi" / "pule.json").unlink()
        (self.korzen / "_logi" / "pule.json").mkdir()
        self.assertFalse(relay.zapisz_pule({"gemini": {}}, agent=self.AGENT))


class TestCzekajIZlecLimit(BazaTestu):
    """Punkty 7, 8, 9: czekaj.py (kod 5 i uwaga o puli zastepczej) oraz zlec.py (kod 5)."""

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

    def test_czekaj_wynik_limit_zwraca_5_i_wypisuje_komunikat(self):
        # nawet przy wlaczonej bramce nie czeka na AUTO.json
        self.cfg["pasy"][self.agent]["bramka"] = {"polecenia": []}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        folder = self.wynik(
            "ZAD-55_2026-11-27",
            {
                "id": "ZAD-55",
                "status": "limit",
                "podsumowanie": "Obie pule wyczerpane.",
                "model": "relay",
                "baza": None,
                "limit": {
                    "gemini": {"rodzaj": "5h", "reset": "2026-11-28T03:15:00", "do": "2026-11-28T03:15:00"},
                    "claude": {"rodzaj": "tydzien", "reset": None, "do": "2026-11-28T00:00:00"},
                },
            },
        )
        kod = czekaj.czekaj(self.agent, "ZAD-55", timeout_min=1)
        self.assertEqual(kod, 5)
        self.assertTrue((folder / "POWIADOMIONY").is_file())
        self.assertTrue(any(str(c[2]).endswith("odbior.py") for c in self.tlo))
        self.assertEqual(
            self.komunikaty[0],
            "LIMIT ANTIGRAVITY: pula gemini: limit 5 h, reset 03:15 dnia 2026-11-28; "
            "pula claude: limit tygodniowy, reset nieznany.",
        )
        self.assertEqual(
            self.komunikaty[1],
            f"Paczka ZAD-55 niewykonana. Zlec ja ponownie przez zlec.py pod nowym ID "
            f"(inny wykonawca albo po resecie) albo zrob sam we wlasnej sesji; "
            f"szczegoly: {folder / 'RAPORT.md'}.",
        )

    def test_czekaj_uwaga_o_puli_zastepczej_z_model_json_i_ze_stanu(self):
        # przypadek 1: MODEL.json (zamowiony claude-*) vs PACZKA.md (Gemini)
        zapisz(self.pas / "input" / "ZAD-60" / "PACZKA.md", "# P\n- **Model:** neon-high\n")
        folder = self.wynik("ZAD-60_2026-11-27", {"id": "ZAD-60", "status": "ok", "podsumowanie": "ok"})
        zapisz(folder / "MODEL.json", json.dumps({"zamowiony": "claude-sonnet-5-5-high"}))
        kod = czekaj.czekaj(self.agent, "ZAD-60", timeout_min=1)
        self.assertEqual(kod, 0)
        self.assertIn("uwaga: paczka szla na puli zastepczej (claude-sonnet-5-5-high)", self.komunikaty)

        # przypadek 2: bez przelaczenia -> brak uwagi
        self.komunikaty.clear()
        zapisz(self.pas / "input" / "ZAD-61" / "PACZKA.md", "# P\n- **Model:** neon-high\n")
        folder2 = self.wynik("ZAD-61_2026-11-27", {"id": "ZAD-61", "status": "ok", "podsumowanie": "ok"})
        zapisz(folder2 / "MODEL.json", json.dumps({"zamowiony": "gemini-4-neon-high"}))
        kod2 = czekaj.czekaj(self.agent, "ZAD-61", timeout_min=1)
        self.assertEqual(kod2, 0)
        self.assertFalse(any("puli zastepczej" in k for k in self.komunikaty))

        # przypadek 3: brak MODEL.json, ale stan rozmowy ma zastepczy: true
        self.komunikaty.clear()
        self.wynik("ZAD-62_2026-11-27", {"id": "ZAD-62", "status": "ok", "podsumowanie": "ok"})
        zapisz(
            self.pas / f"relay_stan_{self.agent}.json",
            json.dumps({
                "_rozmowy": {
                    "conv-62": {
                        "paczki": ["ZAD-62"],
                        "model": "claude-sonnet-5-5-high",
                        "start": 100,
                        "zastepczy": True,
                    }
                }
            }),
        )
        kod3 = czekaj.czekaj(self.agent, "ZAD-62", timeout_min=1)
        self.assertEqual(kod3, 0)
        self.assertIn("uwaga: paczka szla na puli zastepczej (claude-sonnet-5-5-high)", self.komunikaty)

    def test_zlec_przekazuje_kod_5(self):
        agent = "agent_0027"
        pas_dir = self.korzen / agent
        (pas_dir / "input").mkdir(parents=True)
        (pas_dir / "output").mkdir(parents=True)
        self.cfg["pasy"][agent] = {"bez_repo": True}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        zapisz(
            self.korzen / "_narzedzia" / "wykonawcy.json",
            json.dumps({"wlaczone": {"antigravity": True, "subskrypcja": False, "api": False}}),
        )
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=5) as atrapa:
            kod = zlec.main([agent, "ZAD-950", "--cel", "Test limit kod 5"])
        self.assertEqual(kod, 5)
        atrapa.assert_called_once_with(agent, "ZAD-950", 240, nastepny=None)


if __name__ == "__main__":
    unittest.main()
