"""Testy wiader kolejki, stanu przed zleceniem i bezpiecznika termicznego.

Atrapy: zegar symulowany (zlec._teraz/_spij, parametry teraz/zegar/spij), zywe procesy (wiadra.PID_ZYJE),
odczyt temperatury (wiadra.CZYTNIK_TEMPERATURY), wykonawcy (wykonaj_subskrypcja/wykonaj_api) i czekaj.czekaj.
Zero prawdziwych wywolan Claude CLI, API, agentapi i PowerShell.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_odstep_startow import BazaOdstepu  # noqa: E402
from test_pas import zapisz  # noqa: E402
import czekaj  # noqa: E402
import odbior_auto  # noqa: E402
import okna_pul  # noqa: E402
import przelacznik  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import wiadra  # noqa: E402
import wykonawcy  # noqa: E402
import zlec  # noqa: E402

AGENT = "agent_0027"
AGENT2 = "agent_0015"


def iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class BazaWiader(unittest.TestCase):
    """Korzen tymczasowy z dwoma pasami, wykonawcy.json z sekcja wiadra i atrapami zegara, procesow i termiki."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wiadra_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.korzen = self.tmp / "korzen"
        self.t0 = time.time()
        self.zegar = [self.t0]
        for agent in (AGENT, AGENT2):
            (self.korzen / agent / "input").mkdir(parents=True)
            (self.korzen / agent / "output").mkdir(parents=True)
            zapisz(self.korzen / agent / "relay.puls", iso(self.t0) + "\n")
        self.cfg_plik = self.tmp / "pasy.json"
        self.cfg_plik.write_text(json.dumps({"korzen": str(self.korzen), "pasy": {
            AGENT: {"bez_repo": True}, AGENT2: {"bez_repo": True}}}), encoding="utf-8")
        self.zywe = {os.getpid()}
        self.temperatury = [60.0]
        self.odczyty = 0
        self.komunikaty = []
        self.spania = []
        self.przy_spaniu = []
        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen), (czekaj, "PASY", self.cfg_plik), (czekaj, "CO_ILE_S", 0),
            (czekaj.eksport, "uruchom_w_tle", lambda *a, **k: None),
            (wykonawcy, "KORZEN", self.korzen), (wykonawcy, "WYKONAWCY_PLIK", None),
            (przelacznik, "KORZEN", self.korzen), (przelacznik, "WYKONAWCY_PLIK", None),
            (relay, "KORZEN", self.korzen),
            (zlec.eksport, "wypisz", self.komunikaty.append),
            (zlec, "_teraz", lambda: self.zegar[0]), (zlec, "_spij", self.spij),
            (wiadra, "PID_ZYJE", lambda pid: pid in self.zywe),
            (wiadra, "CZYTNIK_TEMPERATURY", self.czytnik),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)
        self.ustaw()

    # --- atrapy ---
    def czytnik(self):
        self.odczyty += 1
        t = self.temperatury.pop(0) if len(self.temperatury) > 1 else self.temperatury[0]
        if isinstance(t, Exception):
            raise t
        return {"temp_c": t, "dlawienie": False, "cpu_proc": 12, "strefa": "\\_TZ.THM0"}

    def spij(self, s):
        self.spania.append(s)
        self.zegar[0] += s
        for agent in (AGENT, AGENT2):           # relay chodzi dalej: puls swiezy w symulowanym czasie
            os.utime(self.korzen / agent / "relay.puls", (self.zegar[0], self.zegar[0]))
        for fn in list(self.przy_spaniu):
            fn(len(self.spania))

    # --- konfiguracja i stan ---
    def ustaw(self, kolejnosc=("subskrypcja", "antigravity", "api"), ag=True, sub=True, api=True,
              api_terminal="repo", wiadra_cfg=None):
        dane = {"kolejnosc": list(kolejnosc), "wlaczone": {"antigravity": ag, "subskrypcja": sub, "api": api},
                "subskrypcja": {"konto": "A" if sub else None,
                                "konta": {"A": {"config_dir": str(self.tmp / "konto_a")}}},
                "api": {"terminal": api_terminal}}
        if wiadra_cfg:
            dane["wiadra"] = wiadra_cfg
        zapisz(self.korzen / "_narzedzia" / "wykonawcy.json", json.dumps(dane))

    def cfg(self):
        return wykonawcy.wczytaj_konfiguracje(korzen=self.korzen)

    def znacznik(self, id_, wykonawca, pid, agent=AGENT2, start=None, lokalna=None):
        dane = {"wykonawca": wykonawca, "pid": pid, "start": iso(self.t0 if start is None else start)}
        if wykonawca == "subskrypcja":
            dane["konto"] = "A"
        if lokalna is not None:
            dane["lokalna"] = lokalna
        zapisz(self.korzen / agent / "input" / id_ / wykonawcy.ZNACZNIK_API, json.dumps(dane))
        self.zywe.add(pid)

    def zetony(self, ile, od):
        stan = wiadra.wczytaj_stan(self.korzen)
        stan["antigravity"] = {"zetony": ile, "od": od}
        zapisz(wiadra.plik_stanu(self.korzen), json.dumps(stan))

    def wydatek(self, usd, czas=None, wykonawca="api"):
        plik = self.korzen / "_logi" / f"pula_{AGENT2}.log"
        plik.parent.mkdir(parents=True, exist_ok=True)
        with open(plik, "a", encoding="utf-8") as f:
            f.write(json.dumps({"czas": iso(self.t0 if czas is None else czas), "wykonawca": wykonawca,
                                "paczki": ["X"], "koszt_usd": usd}) + "\n")

    def stan(self, **kw):
        return wiadra.stan_kolejki(self.korzen, self.cfg(), agent=AGENT, teraz=self.zegar[0], **kw)

    def log_wiader(self):
        plik = self.korzen / "_logi" / "wiadra.log"
        return plik.read_text(encoding="utf-8") if plik.is_file() else ""


class TestZetonyAntigravity(BazaWiader):
    def test_szesc_startow_siodmy_czeka_po_20_min_jeden_wraca(self):
        for _ in range(6):
            self.assertEqual(wiadra.pobierz_zeton(self.korzen, teraz=self.t0), (True, 0))
        ok, za = wiadra.pobierz_zeton(self.korzen, teraz=self.t0 + 60)
        self.assertFalse(ok)
        self.assertEqual(za, 19 * 60)
        self.assertFalse(wiadra.pobierz_zeton(self.korzen, teraz=self.t0 + 20 * 60 - 1)[0])
        self.assertEqual(wiadra.pobierz_zeton(self.korzen, teraz=self.t0 + 20 * 60), (True, 0))
        self.assertFalse(wiadra.pobierz_zeton(self.korzen, teraz=self.t0 + 20 * 60)[0])
        self.assertEqual(wiadra.stan_zetonow(self.korzen, teraz=self.t0 + 120 * 60)[0], 5)   # 2 h: wraca 5 z 6
        self.assertEqual(wiadra.stan_zetonow(self.korzen, teraz=self.t0 + 200 * 60)[0], 6)   # nie ponad pojemnosc

    def test_zwrot_zetonu_i_konfiguracja_pojemnosci(self):
        self.ustaw(wiadra_cfg={"antigravity": {"pojemnosc": 2, "odnowa_min": 5}})
        self.assertTrue(wiadra.pobierz_zeton(self.korzen, teraz=self.t0)[0])
        self.assertTrue(wiadra.pobierz_zeton(self.korzen, teraz=self.t0)[0])
        self.assertEqual(wiadra.pobierz_zeton(self.korzen, teraz=self.t0), (False, 300))
        self.assertTrue(wiadra.zwroc_zeton(self.korzen, teraz=self.t0))
        self.assertTrue(wiadra.pobierz_zeton(self.korzen, teraz=self.t0)[0])

    def test_uszkodzony_stan_daje_pelne_wiadro(self):
        zapisz(wiadra.plik_stanu(self.korzen), "{to nie json")
        self.assertEqual(wiadra.stan_zetonow(self.korzen, teraz=self.t0), (6, 6, 0))
        self.assertTrue(wiadra.pobierz_zeton(self.korzen, teraz=self.t0)[0])


class TestRelayZuzywaZetony(BazaOdstepu):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(okna_pul, "ODSTEP_STARTOW_S", 0)
        p.start()
        self.addCleanup(p.stop)

    def test_relay_startuje_szesc_rozmow_siodma_czeka_na_zeton(self):
        for i in range(1, 8):
            self.paczka_w(self.lane, f"ZAD-{i}")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(len(self.rozmowy), 6)
        log = self.log_pasa(self.AGENT)
        self.assertEqual(log.count("ZAD-7 czeka: brak zetonu Antigravity (nastepny za ok. 20 min)"), 1)
        self.assertTrue((self.lane / "input" / "ZAD-7" / "GOTOWA").is_file())
        self.zegar[0] = self.t0 + 10 * 60
        self.bieg(self.AGENT)
        self.assertEqual(len(self.rozmowy), 6)
        self.zegar[0] = self.t0 + 20 * 60
        self.bieg(self.AGENT)
        self.assertEqual(len(self.rozmowy), 7)
        self.assertIn("ZAD-7", self.rozmowy[6]["tekst"])

    def test_blad_agentapi_oddaje_zeton(self):
        self.paczka_w(self.lane, "ZAD-1")
        with mock.patch.object(relay, "uruchom_rozmowe", return_value=(1, "", "blad")):
            self.assertEqual(self.bieg(self.AGENT), 4)
        self.assertEqual(wiadra.stan_zetonow(self.korzen, teraz=self.zegar[0])[0], 6)

    def test_odstep_startow_oddaje_zeton(self):
        with mock.patch.object(okna_pul, "ODSTEP_STARTOW_S", 45):
            self.paczka_w(self.lane, "ZAD-1")
            self.paczka_w(self.lane, "ZAD-2")
            self.bieg(self.AGENT)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(wiadra.stan_zetonow(self.korzen, teraz=self.zegar[0])[0], 5)

    def test_pingi_nie_zuzywaja_zetonow(self):
        self.cfg["ping_pul"] = self.AGENT
        zapisz(self.cfg_plik, json.dumps(self.cfg))
        piny = []

        def rozmowa(exe, model, tytul, tekst):
            piny.append(model)
            return 0, json.dumps({"conversationId": f"aaaaaaaa-bbbb-cccc-dddd-{len(piny):012d}"}), ""

        okna_pul.sprawdz_i_pinguj(self.korzen, self.AGENT, self.cfg_plik, "agentapi", rozmowa,
                                  lambda agent, tekst: None, teraz=self.zegar[0])
        self.assertEqual(len(piny), 2)
        self.assertEqual(wiadra.stan_zetonow(self.korzen, teraz=self.zegar[0])[0], 6)


class TestRownoleglosc(BazaWiader):
    def test_dwie_paczki_subskrypcji_pelna_trzecia_idzie_na_api(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        st = self.stan(lokalna_api=False)
        self.assertEqual((st["wykonawcy"]["subskrypcja"]["w_toku"], st["wykonawcy"]["subskrypcja"]["ma_miejsce"]),
                         (2, False))
        nazwa, _ = wiadra.wybierz(self.korzen, self.cfg(), ["subskrypcja", "api"], AGENT, "ZAD-3",
                                  teraz=self.t0, lokalna_api=False)
        self.assertEqual(nazwa, "api")

    def test_api_z_terminalem_liczy_sie_do_pracy_lokalnej(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        nazwa, st = wiadra.wybierz(self.korzen, self.cfg(), ["subskrypcja", "api"], AGENT, "ZAD-3",
                                   teraz=self.t0, lokalna_api=True)
        self.assertIsNone(nazwa)
        self.assertEqual(st["wykonawcy"]["api"]["powod"], "pelna praca lokalna")
        self.assertEqual(st["lokalne"]["w_toku"], 2)

    def test_martwy_proces_i_stary_znacznik_zwalniaja_miejsce(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.zywe.discard(222)
        self.assertTrue(self.stan()["wykonawcy"]["subskrypcja"]["ma_miejsce"])
        self.zywe.add(222)
        self.znacznik("ZAD-S2", "subskrypcja", 222, start=self.t0 - wiadra.ZNACZNIK_MAX_S - 10)
        self.assertEqual(self.stan()["wykonawcy"]["subskrypcja"]["w_toku"], 1)

    def test_rezerwacja_chroni_przed_podwojnym_zajeciem(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        n1, _ = wiadra.wybierz(self.korzen, self.cfg(), ["subskrypcja"], AGENT, "ZAD-A", teraz=self.t0)
        n2, _ = wiadra.wybierz(self.korzen, self.cfg(), ["subskrypcja"], AGENT, "ZAD-B", teraz=self.t0)
        self.assertEqual((n1, n2), ("subskrypcja", None))
        wiadra.zwolnij_rezerwacje(self.korzen, AGENT, "ZAD-A")
        self.assertEqual(wiadra.wybierz(self.korzen, self.cfg(), ["subskrypcja"], AGENT, "ZAD-B",
                                        teraz=self.t0)[0], "subskrypcja")

    def test_znacznik_api_bez_terminala_nie_zajmuje_pracy_lokalnej(self):
        self.znacznik("ZAD-P1", "api", 333, lokalna=False)
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        st = self.stan()
        self.assertEqual((st["lokalne"]["w_toku"], st["wykonawcy"]["api"]["w_toku"]), (1, 1))

    def test_przejecie_zapisuje_pole_lokalna(self):
        lane = self.korzen / AGENT
        zapisz(lane / "input" / "ZAD-L" / "PACZKA.md", "# P\n")
        wynik, _, blad = wykonawcy.przejmij_paczke(lane, AGENT, "ZAD-L", "opus", wykonawca="api", lokalna=False)
        self.assertIsNone(blad)
        dane = json.loads((lane / "input" / "ZAD-L" / wykonawcy.ZNACZNIK_API).read_text(encoding="utf-8"))
        self.assertIs(dane["lokalna"], False)

    def test_bramka_liczy_sie_do_pracy_lokalnej_chyba_ze_czeka(self):
        zapisz(self.korzen / "_logi" / "bramka.lock", "123")
        os.utime(self.korzen / "_logi" / "bramka.lock", (self.t0, self.t0))
        st = self.stan()
        self.assertEqual((st["lokalne"]["w_toku"], st["lokalne"]["bramka"]), (1, True))
        wiadra.oznacz_bramka_czeka(self.korzen, "bramka x", self.t0)
        self.assertEqual(self.stan()["lokalne"]["w_toku"], 0)


class TestDziennyLimitApi(BazaWiader):
    def test_po_przekroczeniu_api_pelne_do_polnocy(self):
        self.wydatek(30.0)
        self.wydatek(8.0)
        self.wydatek(50.0, czas=self.t0 - 86400)                 # wczoraj: nie liczy sie
        self.wydatek(9.0, wykonawca="subskrypcja")                # nie api: nie liczy sie
        api = self.stan()["wykonawcy"]["api"]
        self.assertEqual(api["wydane"], 38.0)
        self.assertTrue(api["ma_miejsce"])
        self.wydatek(3.0)
        api = self.stan()["wykonawcy"]["api"]
        self.assertFalse(api["ma_miejsce"])
        self.assertEqual(api["powod"], "dzienny limit USD")
        d = datetime.fromtimestamp(self.t0)
        polnoc = (datetime(d.year, d.month, d.day) + timedelta(days=1)).timestamp()
        self.assertAlmostEqual(api["za_s"], polnoc - self.t0, delta=1)

    def test_rezerwa_5_usd_na_paczke_w_toku(self):
        self.wydatek(36.0)
        self.assertTrue(self.stan()["wykonawcy"]["api"]["ma_miejsce"])
        self.znacznik("ZAD-P1", "api", 333)
        api = self.stan()["wykonawcy"]["api"]
        self.assertFalse(api["ma_miejsce"])
        self.assertEqual(api["powod"], "rezerwa dziennego limitu USD")
        self.assertIsNone(api["za_s"])

    def test_limit_z_konfiguracji(self):
        self.ustaw(wiadra_cfg={"api": {"dzienny_limit_usd": 10}})
        self.wydatek(10.0)
        self.assertFalse(self.stan()["wykonawcy"]["api"]["ma_miejsce"])


class BazaZlecenia(BazaWiader):
    def setUp(self):
        super().setUp()
        self.sub = mock.MagicMock(return_value=(True, None))
        self.api = mock.MagicMock(return_value=(True, None))
        self.czekaj = mock.MagicMock(return_value=0)
        for cel, nazwa, wartosc in ((wykonawcy, "wykonaj_subskrypcja", self.sub),
                                    (wykonawcy, "wykonaj_api", self.api), (zlec.czekaj, "czekaj", self.czekaj)):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def zlec(self, id_, *extra):
        return zlec.main([AGENT, id_, "--cel", "Test wiader", *extra])

    def paczka(self, id_):
        return self.korzen / AGENT / "input" / id_

    def tekst(self):
        return "\n".join(self.komunikaty)


class TestWyborWykonawcy(BazaZlecenia):
    def test_pierwszy_z_miejscem_wedlug_kolejnosci(self):
        self.assertEqual(self.zlec("ZAD-1"), 0)
        self.sub.assert_called_once()
        self.czekaj.assert_not_called()
        self.assertIn("paczka -> subskrypcja A", self.tekst())
        self.assertFalse(wiadra.wczytaj_stan(self.korzen).get("rezerwacje"))     # rezerwacja zwolniona

    def test_subskrypcja_pelna_paczka_idzie_do_antigravity(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.assertEqual(self.zlec("ZAD-2"), 0)
        self.sub.assert_not_called()
        self.czekaj.assert_called_once_with(AGENT, "ZAD-2", 240, nastepny="subskrypcja")
        self.assertTrue((self.paczka("ZAD-2") / "GOTOWA").is_file())
        self.assertIn("paczka -> Antigravity", self.tekst())

    def test_subskrypcja_i_antigravity_pelne_paczka_idzie_na_api(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.zetony(0, self.t0)
        self.assertEqual(self.zlec("ZAD-3"), 0)
        self.api.assert_called_once()
        self.assertEqual(self.api.call_args.kwargs["powod"], "brak miejsca u: subskrypcja A, Antigravity")
        self.assertFalse((self.paczka("ZAD-3") / "GOTOWA").exists())

    def test_po_kodzie_4_z_antigravity_przejscie_przez_wiadra(self):
        self.ustaw(kolejnosc=("antigravity", "subskrypcja", "api"))
        self.czekaj.return_value = 4
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.assertEqual(self.zlec("ZAD-4"), 0)
        self.sub.assert_not_called()                              # subskrypcja pelna: wiadra przepuszczaja do api
        self.api.assert_called_once()
        self.assertIn("wykonawca: przejscie na api (powod: kolejka nie odbiera)", self.tekst())

    def test_wszystko_pelne_czeka_i_przejmuje_po_zwolnieniu(self):
        self.ustaw(api=False)
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.zetony(0, self.t0)
        self.przy_spaniu.append(lambda n: self.zywe.discard(111) if n == 2 else None)
        self.assertEqual(self.zlec("ZAD-5"), 0)
        self.assertEqual(self.spania, [30, 30])
        self.sub.assert_called_once()
        self.czekaj.assert_not_called()
        t = self.tekst()
        self.assertIn("najblizsze miejsce: Antigravity za ok. 20 min (brak zetonu)", t)
        self.assertIn("paczka -> czeka w kolejce", t)
        self.assertIn("kolejka: miejsce wolne po 1 min; paczka -> subskrypcja A", t)
        self.assertFalse(wiadra.wczytaj_stan(self.korzen).get("czekajace"))

    def test_czekajaca_paczka_widoczna_w_stanie(self):
        self.ustaw(api=False)
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.zetony(0, self.t0)
        widziane = []
        self.przy_spaniu.append(lambda n: widziane.append(self.stan()["czekajace"]))
        self.przy_spaniu.append(lambda n: self.zywe.discard(111) if n == 1 else None)
        self.assertEqual(self.zlec("ZAD-5b"), 0)
        self.assertEqual(widziane, [1])

    def test_wszystko_pelne_antigravity_przejmuje_po_powrocie_zetonu(self):
        self.ustaw(api=False)
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.zetony(0, self.t0)
        self.assertEqual(self.zlec("ZAD-6"), 0)
        self.assertEqual(len(self.spania), 40)                    # 20 min po 30 s
        self.czekaj.assert_called_once()
        self.assertTrue((self.paczka("ZAD-6") / "GOTOWA").is_file())

    def test_przekroczone_max_czekanie_kod_5_paczka_zostaje_w_kolejce(self):
        self.ustaw(sub=False, api=False, wiadra_cfg={"max_czekanie_min": 10})
        self.zetony(0, self.t0)
        self.assertEqual(self.zlec("ZAD-7"), 5)
        self.assertEqual(self.spania, [])                         # szacunek 20 min > 10 min: od razu
        self.czekaj.assert_not_called()
        self.assertTrue((self.paczka("ZAD-7") / "GOTOWA").is_file())
        t = self.tekst()
        self.assertIn("KOLEJKA PELNA: brak miejsca u wykonawcow dluzej niz 10 min", t)
        self.assertIn("zostaje w kolejce i ruszy sama", t)
        self.assertIn(f"{AGENT} ZAD-7 --wycofaj", t)

    def test_nieznany_czas_czeka_do_limitu_potem_kod_5(self):
        self.ustaw(ag=False, api=False, wiadra_cfg={"max_czekanie_min": 1})
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.assertEqual(self.zlec("ZAD-8"), 5)
        self.assertEqual(self.spania, [30, 30])
        self.assertIn("subskrypcja A po zakonczeniu paczki w toku (pelna, najpozniej za ok. 90 min)", self.tekst())

    def test_brak_pulsu_relaya_paczka_idzie_do_czekaj_jak_dotad(self):
        self.ustaw(sub=False, api=False)
        (self.korzen / AGENT / "relay.puls").unlink()
        self.czekaj.return_value = 4
        self.assertEqual(self.zlec("ZAD-9a"), 4)
        self.czekaj.assert_called_once_with(AGENT, "ZAD-9a", 240, nastepny=None)
        self.assertEqual(self.spania, [])
        self.assertIn("paczka -> Antigravity (kolejka nie odbiera, czekam na puls)", self.tekst())

    def test_nikt_nie_bedzie_dostepny_kod_5(self):
        self.ustaw(ag=False, sub=False, api=False)
        self.assertEqual(self.zlec("ZAD-9"), 5)
        self.assertIn("zaden wykonawca nie bedzie dostepny", self.tekst())

    def test_wycofaj(self):
        self.ustaw(sub=False, api=False, wiadra_cfg={"max_czekanie_min": 10})
        self.zetony(0, self.t0)
        self.assertEqual(self.zlec("ZAD-10"), 5)
        self.komunikaty.clear()
        self.assertEqual(zlec.main([AGENT, "ZAD-10", "--wycofaj"]), 0)
        arch = self.korzen / AGENT / "input" / "_archiwum" / "ZAD-10"
        self.assertFalse(self.paczka("ZAD-10").exists())
        self.assertTrue((arch / "PACZKA.md").is_file())
        self.assertFalse((arch / "GOTOWA").exists())
        self.assertIn("WYCOFANO", self.tekst())
        self.assertEqual(zlec.main([AGENT, "ZAD-10", "--wycofaj"]), 2)          # juz nie ma w input

    def test_wycofaj_odmawia_gdy_paczka_ruszyla(self):
        zapisz(self.paczka("ZAD-11") / "PACZKA.md", "# P\n")
        zapisz(self.paczka("ZAD-11") / "GOTOWA", "")
        self.znacznik("ZAD-11", "api", 333, agent=AGENT)
        self.assertEqual(zlec.main([AGENT, "ZAD-11", "--wycofaj"]), 2)
        self.assertTrue((self.paczka("ZAD-11") / "GOTOWA").is_file())
        self.assertIn("NIE WYCOFANO: paczka juz przejeta przez wykonawce api", self.tekst())

    def test_czekajacy_zlec_konczy_po_wycofaniu(self):
        self.ustaw(api=False)
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.zetony(0, self.t0)
        self.przy_spaniu.append(lambda n: zlec.wycofaj(AGENT, "ZAD-12") if n == 1 else None)
        self.assertEqual(self.zlec("ZAD-12"), 5)
        self.assertIn("Paczka ZAD-12 wycofana z kolejki; koncze czekanie.", self.tekst())
        self.sub.assert_not_called()


class TestStanPrzedZleceniem(BazaZlecenia):
    def przygotuj(self):
        self.zetony(4, self.t0 - 8 * 60)
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.wydatek(3.10)
        self.temperatury = [82.1]

    def test_linia_przy_zleceniu(self):
        self.przygotuj()
        self.assertEqual(self.zlec("ZAD-20"), 0)
        self.assertIn("kolejka: Antigravity 2/6 (nastepne miejsce za 12 min), subskrypcja A 1/2, "
                      "API 0/2 (dzis 3.10 z 40 USD), temp 82 C; paczka -> subskrypcja A", self.komunikaty)

    def test_stan_tabela(self):
        self.przygotuj()
        self.assertEqual(zlec.main(["--stan"]), 0)
        self.assertEqual(len(self.komunikaty), 1)
        linie = self.komunikaty[0].splitlines()
        self.assertLessEqual(len(linie), 12)
        t = self.komunikaty[0]
        self.assertIn("Antigravity", t)
        self.assertIn("subskrypcja A", t)
        self.assertIn("1/2", t)
        self.assertIn("API dzis: 3.10 z 40 USD", t)
        self.assertIn("temperatura: 82 C (prog 92 C); bezpiecznik: nie", t)
        self.assertEqual(zlec.main([AGENT, "--stan"]), 2)

    def test_linia_bez_czekania(self):
        self.przygotuj()
        self.assertEqual(self.zlec("ZAD-21", "--bez-czekania"), 0)
        self.assertTrue(any(k.startswith("kolejka: Antigravity 2/6") and k.endswith(
            "paczka -> Antigravity (kolejka relaya, bez czekania)") for k in self.komunikaty), self.komunikaty)

    def test_przelacznik_status_i_uzycie_pokazuja_wiadra(self):
        import uzycie
        self.przygotuj()
        with mock.patch.object(wykonawcy, "sprawdz_logowanie_subskrypcji", return_value={"ok": False}):
            tekst = przelacznik.formatuj_status(korzen=self.korzen, teraz=self.t0)
        self.assertIn("wiadra kolejki:", tekst)
        self.assertIn("API dzis: 3.10 z 40 USD", tekst)
        raport = uzycie.podsumuj(self.korzen)
        self.assertIn("## Wiadra kolejki", raport)
        self.assertIn("API dzis: 3.10 z 40 USD", raport)


class TestTermika(BazaZlecenia):
    def test_parsuj_cim(self):
        p = wiadra.parsuj_cim('{"cpu":2,"strefy":[{"Name":"A","HighPrecisionTemperature":3252,'
                              '"PercentPassiveLimit":100},{"Name":"B","HighPrecisionTemperature":3552,'
                              '"PercentPassiveLimit":100}]}')
        self.assertEqual((p["temp_c"], p["strefa"], p["dlawienie"], p["cpu_proc"]), (82.05, "B", False, 2))
        p = wiadra.parsuj_cim('{"cpu":null,"strefy":{"Name":"A","HighPrecisionTemperature":3000,'
                              '"PercentPassiveLimit":80}}')
        self.assertEqual((p["temp_c"], p["dlawienie"], p["cpu_proc"]), (26.85, True, None))
        with self.assertRaises(ValueError):
            wiadra.parsuj_cim('{"cpu":1,"strefy":[]}')

    def test_dlawienie_i_wylaczony_bezpiecznik(self):
        cfg = wiadra.konfiguracja()
        self.assertTrue(wiadra.czy_goraco({"temp_c": 70.0, "dlawienie": True}, cfg))
        self.assertFalse(wiadra.czy_goraco({"temp_c": 70.0, "dlawienie": False}, cfg))
        self.assertTrue(wiadra.czy_goraco({"temp_c": 92.0, "dlawienie": False}, cfg))
        cfg["termika"]["wlaczona"] = False
        self.assertFalse(wiadra.czy_goraco({"temp_c": 99.0, "dlawienie": True}, cfg))

    def test_pamiec_podreczna_30_s(self):
        wiadra.odczytaj_termike(self.korzen, teraz=self.t0)
        wiadra.odczytaj_termike(self.korzen, teraz=self.t0 + 29)
        self.assertEqual(self.odczyty, 1)
        wiadra.odczytaj_termike(self.korzen, teraz=self.t0 + 30)
        self.assertEqual(self.odczyty, 2)

    def test_powyzej_progu_start_lokalny_czeka_po_spadku_rusza(self):
        self.temperatury = [95.0, 95.0, 80.0]
        self.assertEqual(self.zlec("ZAD-30"), 0)
        self.assertEqual(self.spania, [30, 30])
        self.sub.assert_called_once()
        self.assertEqual(self.sub.call_args.kwargs["pomiar"]["temp_c"], 80.0)
        self.assertIn("czeka na spadek temperatury, temperatura 95 C (prog 92 C)", self.tekst())

    def test_po_20_min_rusza_mimo_to(self):
        self.temperatury = [99.0]
        self.assertEqual(self.zlec("ZAD-31"), 0)
        self.assertEqual(sum(self.spania), 20 * 60)
        self.sub.assert_called_once()
        self.assertIn("rusza mimo bezpiecznika po 20 min", self.log_wiader())

    def test_blad_odczytu_nie_blokuje(self):
        self.temperatury = [OSError("brak CIM")]
        self.assertEqual(self.zlec("ZAD-32"), 0)
        self.assertEqual(self.spania, [])
        self.sub.assert_called_once()
        self.assertIsNone(self.sub.call_args.kwargs["pomiar"]["temp_c"])
        self.assertEqual(self.log_wiader().count("ostrzezenie: blad odczytu temperatury"), 1)
        self.assertIn("temp ?", self.tekst())

    def test_antigravity_nie_czeka(self):
        self.ustaw(kolejnosc=("antigravity", "subskrypcja", "api"))
        self.temperatury = [99.0]
        self.assertEqual(self.zlec("ZAD-33"), 0)
        self.czekaj.assert_called_once()
        self.assertEqual(self.spania, [])
        self.assertIn("temp 99 C (bezpiecznik); paczka -> Antigravity", self.tekst())

    def test_api_bez_terminala_nie_czeka(self):
        self.ustaw(kolejnosc=("api",), api_terminal="repo")
        self.temperatury = [99.0]
        self.assertEqual(self.zlec("ZAD-34"), 0)
        self.api.assert_called_once()
        self.assertEqual(self.spania, [])

    def test_temperatura_w_logu_puli(self):
        wynik = self.korzen / AGENT / "output" / "ZAD-35_x"
        wynik.mkdir(parents=True)
        wykonawcy._zapisz_log_i_model(self.korzen, AGENT, "ZAD-35", wynik, {}, "opus", {}, "test",
                                      wykonawca="api", pomiar={"temp_c": 82.1, "cpu_proc": 30})
        wpis = json.loads((self.korzen / "_logi" / f"pula_{AGENT}.log").read_text(encoding="utf-8"))
        self.assertEqual((wpis["temp_c"], wpis["cpu_proc"]), (82.1, 30))


class TestBramka(BazaWiader):
    def setUp(self):
        super().setUp()
        self.blokada = self.korzen / "_logi" / "bramka.lock"
        zapisz(self.blokada, str(os.getpid()))
        self.logi = []

    def log(self, tekst, poziom="INFO"):
        self.logi.append(tekst)

    def czekaj_bramke(self):
        return odbior_auto.czekaj_na_prace_lokalna(self.korzen, AGENT2, self.blokada, self.log,
                                                   spij=self.spij, zegar=lambda: self.zegar[0])

    def test_bramka_czeka_na_miejsce_pracy_lokalnej(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-P1", "api", 333)
        widziane = []
        self.przy_spaniu.append(lambda n: widziane.append(wiadra.bramka_czeka(self.korzen, self.zegar[0])))
        self.przy_spaniu.append(lambda n: self.zywe.discard(333) if n == 2 else None)
        pomiar = self.czekaj_bramke()
        self.assertEqual(self.spania, [30, 30])
        self.assertTrue(all(widziane))                            # czekaj.py widzi, ze bramka czeka
        self.assertIsNone(wiadra.bramka_czeka(self.korzen, self.zegar[0]))
        self.assertEqual(pomiar["temp_c"], 60.0)
        self.assertTrue(any("czeka na miejsce pracy lokalnej (2/2)" in t for t in self.logi), self.logi)
        self.assertTrue(any("start bramki: temp_c=60.0" in t for t in self.logi), self.logi)

    def test_bramka_po_60_min_rusza_mimo_to(self):
        self.znacznik("ZAD-S1", "subskrypcja", 111)
        self.znacznik("ZAD-S2", "subskrypcja", 222)
        self.czekaj_bramke()
        self.assertEqual(sum(self.spania), 60 * 60)
        self.assertIn("rusza mimo braku miejsca pracy lokalnej po 60 min (2/2)", self.log_wiader())

    def test_bramka_podlega_bezpiecznikowi(self):
        self.temperatury = [95.0, 80.0]
        self.czekaj_bramke()
        self.assertEqual(self.spania, [30])
        self.assertTrue(any("czeka na spadek temperatury" in t for t in self.logi), self.logi)

    def test_czekaj_nie_liczy_czasu_gdy_bramka_czeka(self):
        wynik = self.korzen / AGENT2 / "output" / "ZAD-40_2026-12-02"
        zapisz(wynik / "DONE.json", json.dumps({"status": "ok", "podsumowanie": "x"}))
        stary = time.time() - 3600                                # DONE sprzed godziny (> 45 min czekania)
        os.utime(wynik / "DONE.json", (stary, stary))
        wiadra.oznacz_bramka_czeka(self.korzen, "bramka", time.time())
        wypisane = []

        def spij(_s):
            zapisz(wynik / "AUTO.json", json.dumps({"bramka": "zielona", "poziom": "A"}))

        with mock.patch.object(czekaj.eksport, "wypisz", wypisane.append):
            kod = czekaj.dostarcz_wynik(AGENT2, "ZAD-40", wynik, pas={"bramka": {"polecenia": []}},
                                        cfg={}, pasy_plik=self.cfg_plik, spij=spij)
        self.assertEqual(kod, 0)
        self.assertIn("kolejka: bramka czeka na miejsce pracy lokalnej albo spadek temperatury", wypisane)
        self.assertTrue(any(w.startswith("bramka: zielona") for w in wypisane), wypisane)


class TestKonfiguracja(BazaWiader):
    def test_domyslne_i_zle_wartosci(self):
        self.assertEqual(wiadra.konfiguracja({}), wiadra.DOMYSLNE)
        cfg = wiadra.konfiguracja({"wiadra": {"antigravity": {"pojemnosc": "x", "odnowa_min": 0},
                                              "termika": {"wlaczona": "nie", "prog_c": 85},
                                              "max_czekanie_min": -5, "lokalne": {"max_razem": 3}}})
        self.assertEqual(cfg["antigravity"], {"pojemnosc": 6, "odnowa_min": 20})
        self.assertEqual(cfg["termika"], {"prog_c": 85.0, "wlaczona": True})
        self.assertEqual((cfg["max_czekanie_min"], cfg["lokalne"]["max_razem"]), (60, 3))

    def test_sekcja_wiadra_przechodzi_przez_wykonawcy_i_przelacznik(self):
        self.ustaw(wiadra_cfg={"api": {"dzienny_limit_usd": 15}})
        self.assertEqual(self.cfg()["wiadra"], {"api": {"dzienny_limit_usd": 15}})
        przelacznik.ustaw_subskrypcje("off", korzen=self.korzen)
        dane = json.loads((self.korzen / "_narzedzia" / "wykonawcy.json").read_text(encoding="utf-8"))
        self.assertEqual(dane["wiadra"], {"api": {"dzienny_limit_usd": 15}})

    def test_domyslne_wartosci_stalej(self):
        self.assertEqual(wiadra.DOMYSLNE, {
            "antigravity": {"pojemnosc": 6, "odnowa_min": 20},
            "subskrypcja": {"rownolegle": 2},
            "api": {"rownolegle": 2, "dzienny_limit_usd": 40.0},
            "termika": {"prog_c": 92.0, "wlaczona": True},
            "lokalne": {"max_razem": 2},
            "max_czekanie_min": 60,
        })

    def test_plik_wykonawcy_json_ma_poprawna_sekcje_wiadra(self):
        # struktura sekcji, nie biezacy stan: wartosci (prog_c, rownolegle, max_razem) zmienia sie recznie
        dane = json.loads((KOD / "wykonawcy.example.json").read_text(encoding="utf-8-sig"))
        self.assertIn("wiadra", dane)
        sur = dane["wiadra"]
        self.assertEqual(sorted(sur), sorted(wiadra.DOMYSLNE))
        for sekcja, dom in wiadra.DOMYSLNE.items():
            if isinstance(dom, dict):
                self.assertIsInstance(sur[sekcja], dict, sekcja)
                self.assertEqual(sorted(sur[sekcja]), sorted(dom), sekcja)

        def liczba(wartosc, nazwa, calkowita=False):
            self.assertNotIsInstance(wartosc, bool, nazwa)
            self.assertIsInstance(wartosc, int if calkowita else (int, float), nazwa)
            self.assertGreater(wartosc, 0, nazwa)

        liczba(sur["antigravity"]["pojemnosc"], "antigravity.pojemnosc", True)
        liczba(sur["antigravity"]["odnowa_min"], "antigravity.odnowa_min")
        liczba(sur["subskrypcja"]["rownolegle"], "subskrypcja.rownolegle", True)
        liczba(sur["api"]["rownolegle"], "api.rownolegle", True)
        liczba(sur["api"]["dzienny_limit_usd"], "api.dzienny_limit_usd")
        liczba(sur["lokalne"]["max_razem"], "lokalne.max_razem", True)
        liczba(sur["max_czekanie_min"], "max_czekanie_min")
        liczba(sur["termika"]["prog_c"], "termika.prog_c")
        self.assertGreaterEqual(sur["termika"]["prog_c"], 60)
        self.assertLessEqual(sur["termika"]["prog_c"], 100)
        self.assertIsInstance(sur["termika"]["wlaczona"], bool)

        # plik wczytuje sie bez cichego powrotu do wartosci domyslnych
        cfg = wiadra.konfiguracja(dane)
        for sekcja, dom in wiadra.DOMYSLNE.items():
            if isinstance(dom, dict):
                for klucz in dom:
                    self.assertEqual(cfg[sekcja][klucz], sur[sekcja][klucz], f"{sekcja}.{klucz}")
            else:
                self.assertEqual(cfg[sekcja], sur[sekcja], sekcja)


if __name__ == "__main__":
    unittest.main()
