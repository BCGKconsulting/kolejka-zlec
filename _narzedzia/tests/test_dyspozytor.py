"""Testy dyspozytora relaya: paczki bez czekajacego agenta, limit, wznowienie, postoj, powiadomienia.

Atrapy: zegar (time.time), zywe procesy (wiadra.PID_ZYJE), proces wykonawcy (relay.URUCHOM_WYKONAWCE),
agentapi (uruchom_rozmowe z RelayTestu), sdk_run (wykonawcy.uruchom_sdk_run), odczyt temperatury i puls relaya.
Zero prawdziwych wywolan Claude CLI, API, agentapi i PowerShell; zaden proces wykonawcy nie startuje naprawde.
"""
import json
import os
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_odstep_startow import BazaOdstepu  # noqa: E402
from test_pas import zapisz  # noqa: E402
import czekaj  # noqa: E402
import odbior  # noqa: E402
import okna_pul  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import wiadra  # noqa: E402
import wykonawcy  # noqa: E402
import zlec  # noqa: E402


def iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class BazaDyspozytora(BazaOdstepu):
    """Dwa pasy relaya (agent_0099, agent_0098), zegar symulowany, atrapa procesu wykonawcy."""

    def setUp(self):
        super().setUp()
        self.zywe = {os.getpid()}
        self.uruchomione = []
        self.komunikaty = []
        self.pasy_plik = self.korzen / "_narzedzia" / "pasy.json"
        for cel, nazwa, wartosc in (
            (okna_pul, "ODSTEP_STARTOW_S", 0),
            (wiadra, "PID_ZYJE", lambda pid: pid in self.zywe),
            (wiadra, "CZYTNIK_TEMPERATURY", lambda: {"temp_c": 60.0, "dlawienie": False, "cpu_proc": 5,
                                                     "strefa": "TZ"}),
            (wiadra, "_puls_swiezy", lambda lane, teraz: True),      # relay chodzi (puls w symulowanym czasie)
            (relay, "URUCHOM_WYKONAWCE", self.uruchom),
            (wykonawcy, "KORZEN", self.korzen), (wykonawcy, "WYKONAWCY_PLIK", None),
            (czekaj, "KORZEN", self.korzen), (czekaj, "PASY", self.pasy_plik), (czekaj, "CO_ILE_S", 0),
            (czekaj.eksport, "uruchom_w_tle", lambda *a, **k: None),
            (czekaj.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    # --- atrapy i pomocnicze ---
    def uruchom(self, cmd):
        pid = 50001 + len(self.uruchomione)
        self.uruchomione.append(list(cmd))
        self.zywe.add(pid)
        return pid

    def przekazane(self):
        """[(pas, ID, wykonawca)] z polecen uruchomienia wykonawcy."""
        wynik = []
        for c in self.uruchomione:
            i = c.index("--wykonaj")
            wynik.append((c[i + 1], c[i + 2], c[c.index("--wykonawca") + 1]))
        return wynik

    def ustaw_wyk(self, ag=True, sub=True, api=False, kolejnosc=("subskrypcja", "antigravity", "api"),
                  wiadra_cfg=None):
        dane = {"kolejnosc": list(kolejnosc), "wlaczone": {"antigravity": ag, "subskrypcja": sub, "api": api},
                "subskrypcja": {"konto": "A" if sub else None,
                                "konta": {"A": {"config_dir": str(self.tmp / "konto_a")}}},
                "api": {"terminal": "zawsze"}}
        if wiadra_cfg:
            dane["wiadra"] = wiadra_cfg
        zapisz(self.korzen / "_narzedzia" / "wykonawcy.json", json.dumps(dane))

    def zetony(self, ile):
        stan = wiadra.wczytaj_stan(self.korzen)
        stan["antigravity"] = {"zetony": ile, "od": self.zegar[0]}
        zapisz(wiadra.plik_stanu(self.korzen), json.dumps(stan))

    def pule(self, do_ts):
        wpis = {"rodzaj": "5h", "reset": iso(do_ts), "do": iso(do_ts)}
        zapisz(self.korzen / "_logi" / "pule.json", json.dumps({"gemini": dict(wpis), "claude": dict(wpis)}))

    def wynik_limit(self, lane, id_, do_ts, data="2026-12-01"):
        d = lane / "output" / f"{id_}_{data}"
        skrot = {"rodzaj": "5h", "reset": iso(do_ts), "do": iso(do_ts)}
        zapisz(d / "RAPORT.md", "# Limit\n")
        zapisz(d / "DONE.json", json.dumps({"id": id_, "status": "limit", "model": "relay", "baza": None,
                                            "limit": {"gemini": skrot, "claude": skrot}}))
        return d

    def rezerwacje(self):
        return wiadra.wczytaj_stan(self.korzen).get("rezerwacje") or {}

    def czekajacy(self, lane, id_, pid):
        zapisz(lane / "input" / id_ / wiadra.ZNACZNIK_CZEKAJACY,
               json.dumps({"pid": pid, "kto": "zlec.py", "od": iso(self.zegar[0])}))


class TestPaczkaBezCzekania(BazaDyspozytora):
    def test_bez_czekania_wyczerpany_antigravity_idzie_do_subskrypcji_bez_podwojnego_startu(self):
        self.ustaw_wyk(sub=True, api=False, wiadra_cfg={"subskrypcja": {"rownolegle": 1}})
        self.zetony(0)
        self.assertEqual(self.bieg(self.AGENT), 0)                    # puls pasa przed zleceniem
        kod = zlec.main([self.AGENT, "ZAD-1", "--cel", "Analiza", "--typ", "dokument", "--bez-czekania"])
        self.assertEqual(kod, 0)
        folder = self.lane / "input" / "ZAD-1"
        self.assertTrue((folder / "GOTOWA").is_file())
        self.assertFalse((folder / wiadra.ZNACZNIK_CZEKAJACY).exists())     # nikt nie czeka na wynik

        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.przekazane(), [(self.AGENT, "ZAD-1", "subskrypcja")])
        c = self.uruchomione[0]
        self.assertEqual(Path(c[2]).name, "wykonawcy.py")
        self.assertEqual(c[1], "-I")
        self.assertEqual(c[c.index("--korzen") + 1], str(self.korzen))
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self.rezerwacje()[f"{self.AGENT}/ZAD-1"]["pid"], 50001)   # miejsce zajmuje proces
        self.assertIn("ZAD-1: brak czekajacego agenta; przekazano wykonawcy subskrypcja A", self.log_pasa(self.AGENT))

        # kolejny bieg: proces zyje, paczka nie startuje drugi raz (ani u wykonawcy, ani w Antigravity)
        self.zegar[0] += 60
        self.zetony(6)
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(len(self.uruchomione), 1)
        self.assertEqual(self.rozmowy, [])

        # inny pas: miejsce subskrypcji zajete przez proces z pasa 0099 (1/1), brak zetonu: paczka czeka
        self.zetony(0)
        self.paczka_w(self.lane2, "ZAD-2")
        self.assertEqual(self.bieg(self.AGENT2), 0)
        self.assertEqual(len(self.uruchomione), 1)
        self.assertEqual(self.rozmowy, [])
        # proces wykonawcy sie skonczyl: miejsce wolne, paczka z drugiego pasu rusza u subskrypcji
        self.zywe.discard(50001)
        self.assertEqual(self.bieg(self.AGENT2), 0)
        self.assertEqual(self.przekazane()[-1], (self.AGENT2, "ZAD-2", "subskrypcja"))

    def test_kolejnosc_antigravity_pierwsza_z_zetonem_bez_procesu(self):
        self.ustaw_wyk(sub=True, kolejnosc=("antigravity", "subskrypcja"))
        self.paczka_w(self.lane, "ZAD-1")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.uruchomione, [])
        self.assertEqual(len(self.rozmowy), 1)

    def test_bez_pliku_wykonawcy_relay_jak_dotad_tylko_antigravity(self):
        self.zetony(0)
        self.paczka_w(self.lane, "ZAD-1")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.uruchomione, [])
        self.assertIn("ZAD-1 czeka: brak zetonu Antigravity", self.log_pasa(self.AGENT))


class TestPilnowanaPaczka(BazaDyspozytora):
    def test_zywy_zlec_blokuje_martwy_pid_nie(self):
        self.ustaw_wyk(sub=True)
        self.zetony(0)
        self.paczka_w(self.lane, "ZAD-1")
        self.czekajacy(self.lane, "ZAD-1", 777)
        self.zywe.add(777)
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.uruchomione, [])
        self.zywe.discard(777)                                          # zlec.py juz nie zyje
        self.zegar[0] += 60
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.przekazane(), [(self.AGENT, "ZAD-1", "subskrypcja")])

    def test_zlec_z_czekaniem_stawia_i_zdejmuje_znacznik(self):
        self.ustaw_wyk(sub=False, api=False)                            # tylko Antigravity: zlec.py czeka na wynik
        self.assertEqual(self.bieg(self.AGENT), 0)
        folder = self.lane / "input" / "ZAD-5"
        widziane = []

        def _czekaj(agent, id_, timeout, nastepny=None):
            widziane.append(wiadra.czekajacy(folder))
            # w tym czasie relay nie przekazuje paczki wykonawcy lokalnemu
            self.ustaw_wyk(sub=True)
            self.zetony(0)
            self.bieg(self.AGENT)
            widziane.append(list(self.uruchomione))
            return 0

        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=_czekaj):
            self.assertEqual(zlec.main([self.AGENT, "ZAD-5", "--cel", "x", "--typ", "dokument"]), 0)
        self.assertEqual(widziane[0]["kto"], "zlec.py")
        self.assertEqual(widziane[0]["pid"], os.getpid())
        self.assertEqual(widziane[1], [])
        self.assertFalse((folder / wiadra.ZNACZNIK_CZEKAJACY).exists())

    def test_czekaj_samodzielnie_pilnuje_paczki(self):
        folder = self.lane / "input" / "ZAD-6"
        zapisz(folder / "GOTOWA", "")
        stan = []
        with mock.patch.object(czekaj, "kolejka_zyje", return_value=False), \
                mock.patch.object(czekaj, "BRAK_PULSU_PROB", 1), \
                mock.patch.object(czekaj, "wypisz_brak_kolejki", lambda *a: stan.append(wiadra.czekajacy(folder))):
            self.assertEqual(czekaj.czekaj(self.AGENT, "ZAD-6", timeout_min=1, spij=lambda s: None), 4)
        self.assertEqual(stan[0]["kto"], "czekaj.py")
        self.assertFalse((folder / wiadra.ZNACZNIK_CZEKAJACY).exists())


class TestStatusLimit(BazaDyspozytora):
    def test_brak_limitu_gdy_pula_wroci_w_ciagu_max_czekania(self):
        self.ustaw_wyk(sub=False, api=False)
        self.pule(self.t0 + 30 * 60)
        self.paczka_w(self.lane, "ZAD-1")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(list((self.lane / "output").glob("ZAD-1_*")), [])
        self.assertTrue((self.lane / "input" / "ZAD-1" / "GOTOWA").is_file())
        self.assertEqual(self.log_pasa(self.AGENT).count("ZAD-1 czeka: obie pule Antigravity wyczerpane"), 1)
        self.assertEqual(self.rozmowy, [])

    def test_brak_limitu_gdy_subskrypcja_zwolni_miejsce(self):
        self.ustaw_wyk(sub=True, wiadra_cfg={"subskrypcja": {"rownolegle": 1}})
        zapisz(self.lane2 / "input" / "ZAD-S" / wykonawcy.ZNACZNIK_API,
               json.dumps({"wykonawca": "subskrypcja", "pid": 888, "start": iso(self.t0), "konto": "A"}))
        self.zywe.add(888)
        self.pule(self.t0 + 5 * 3600)
        self.paczka_w(self.lane, "ZAD-1")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(list((self.lane / "output").glob("ZAD-1_*")), [])
        self.assertIn("ale subskrypcja A bedzie dostepny", self.log_pasa(self.AGENT))

    def test_limit_gdy_nikt_nie_bedzie_dostepny(self):
        self.ustaw_wyk(sub=False, api=False)
        self.pule(self.t0 + 2 * 3600)
        self.paczka_w(self.lane, "ZAD-1")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.done("ZAD-1")["status"], "limit")

    def test_limit_dla_paczki_pilnowanej_przez_zlec(self):
        self.ustaw_wyk(sub=False, api=False)
        self.pule(self.t0 + 30 * 60)
        self.paczka_w(self.lane, "ZAD-1")
        self.czekajacy(self.lane, "ZAD-1", 777)
        self.zywe.add(777)
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.done("ZAD-1")["status"], "limit")         # zlec.py przechodzi dalej po kodzie 5


class TestWznowienie(BazaDyspozytora):
    def test_wznowienie_po_powrocie_puli_tylko_raz(self):
        self.ustaw_wyk(sub=False, api=False)
        reset = self.t0 + 600
        self.pule(reset)
        self.paczka_w(self.lane, "ZAD-1")
        stary = self.wynik_limit(self.lane, "ZAD-1", reset)
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertTrue(stary.is_dir())                                  # pula jeszcze wyczerpana
        self.assertEqual(self.rozmowy, [])

        self.zegar[0] = reset + 60
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertFalse(stary.exists())
        self.assertEqual(len(list((self.lane / "output" / "_limit").glob("ZAD-1_2026-12-01_*"))), 1)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-1", self.rozmowy[0]["tekst"])
        self.assertIn("ZAD-1: wznowienie po limicie (miejsce: Antigravity)", self.log_pasa(self.AGENT))

        # ten sam wynik limit (to samo `do`) pojawia sie znowu: bez drugiego wznowienia po tym samym resecie
        drugi = self.wynik_limit(self.lane, "ZAD-1", reset, data="2026-12-02")
        self.zegar[0] = reset + 3 * 3600
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertTrue(drugi.is_dir())
        self.assertEqual(len(self.rozmowy), 1)

        # nowy limit (inny reset) po swoim resecie: znowu jedno wznowienie
        drugi_reset = self.zegar[0] - 60
        self.wynik_limit(self.lane, "ZAD-1", drugi_reset, data="2026-12-02")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(len(self.rozmowy), 2)

    def test_wznowienie_u_subskrypcji_gdy_zwolni_sie_miejsce(self):
        self.ustaw_wyk(sub=True, wiadra_cfg={"subskrypcja": {"rownolegle": 1}})
        self.pule(self.t0 + 5 * 3600)
        zapisz(self.lane2 / "input" / "ZAD-S" / wykonawcy.ZNACZNIK_API,
               json.dumps({"wykonawca": "subskrypcja", "pid": 888, "start": iso(self.t0), "konto": "A"}))
        self.zywe.add(888)
        self.paczka_w(self.lane, "ZAD-1")
        stary = self.wynik_limit(self.lane, "ZAD-1", self.t0 + 5 * 3600)
        zapisz(self.lane / "_stan_odbioru.json", json.dumps({"odebrane": [stary.name], "zawieszone": []}))
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertTrue(stary.is_dir())
        self.assertEqual(self.uruchomione, [])

        self.zywe.discard(888)                                          # subskrypcja skonczyla inna paczke
        self.zegar[0] += 60
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertFalse(stary.exists())
        self.assertEqual(self.przekazane(), [(self.AGENT, "ZAD-1", "subskrypcja")])
        odebrane = json.loads((self.lane / "_stan_odbioru.json").read_text(encoding="utf-8"))["odebrane"]
        self.assertNotIn(stary.name, odebrane)                          # nowy wynik pod ta sama nazwa: zgloszony

    def test_paczka_pilnowana_nie_jest_wznawiana(self):
        self.ustaw_wyk(sub=False, api=False)
        self.paczka_w(self.lane, "ZAD-1")
        stary = self.wynik_limit(self.lane, "ZAD-1", self.t0 - 60)
        self.czekajacy(self.lane, "ZAD-1", 777)
        self.zywe.add(777)
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertTrue(stary.is_dir())
        self.assertEqual(self.rozmowy, [])


class TestPostojBezSladu(BazaDyspozytora):
    def przygotuj(self):
        conv = "conv-postoj"
        stan = {"_rozmowy": {conv: {"paczki": ["ZAD-1"], "model": "gemini-4-neon-high", "start": self.t0 - 3600}},
                "ZAD-1": self.t0 - 3600}
        wyn = self.lane / "output" / "ZAD-1_2026-12-02"
        zapisz(wyn / "notatka.md", "czesc pracy\n")
        db = self.tmp / "conv" / f"{conv}.db"
        zapisz(db, "zwykla praca bez bledow")
        mtime = db.stat().st_mtime
        return conv, stan, wyn, mtime + relay.POSTOJ_S + 60

    def test_postoj_przy_wyczerpanej_puli_jest_limitem(self):
        conv, stan, wyn, teraz = self.przygotuj()
        self.pule(teraz + 3600)
        pule_przed = (self.korzen / "_logi" / "pule.json").read_text(encoding="utf-8")
        self.assertTrue(relay.sprawdz_postoje(self.AGENT, self.lane, stan, teraz))
        self.assertFalse(wyn.exists())
        kat = list((self.lane / "output" / "_limit").glob("ZAD-1_2026-12-02_*"))
        self.assertEqual(len(kat), 1)
        limit = json.loads((kat[0] / "LIMIT.json").read_text(encoding="utf-8"))
        self.assertEqual(limit["pula"], "gemini")
        self.assertIn("bez sladu limitu", limit["probka"])
        self.assertIs(stan["_rozmowy"][conv]["limit"], True)
        self.assertNotIn("ZAD-1", stan)
        self.assertEqual((self.korzen / "_logi" / "pule.json").read_text(encoding="utf-8"), pule_przed)
        self.assertIn("traktuje jak przerwana limitem", self.log_pasa(self.AGENT))

    def test_postoj_przy_niewyczerpanej_puli_tylko_wpis(self):
        conv, stan, wyn, teraz = self.przygotuj()
        self.assertTrue(relay.sprawdz_postoje(self.AGENT, self.lane, stan, teraz))
        self.assertTrue(wyn.is_dir())
        self.assertFalse(stan["_rozmowy"][conv].get("limit"))
        self.assertIn(f"rozmowa {conv} stoi od", self.log_pasa(self.AGENT))
        self.assertIn("bez sladu limitu", self.log_pasa(self.AGENT))


class TestPowiadomienia(BazaDyspozytora):
    def log_odbioru(self, *_a, **_k):
        pass

    def przyjmij(self, folder):
        stan = {"odebrane": [], "zawieszone": []}
        plik = self.lane / "_stan_odbioru.json"
        cfg = dict(self.cfg, korzen=str(self.korzen))
        odbior.przyjmij_wynik(cfg, self.AGENT, folder, stan, plik, self.log_odbioru, dry_run=False)
        nowe = self.korzen / "_nowe.json"
        return stan, (json.loads(nowe.read_text(encoding="utf-8")) if nowe.is_file() else [])

    def test_brak_wpisu_gdy_paczke_przejal_wykonawca(self):
        self.ustaw_wyk(sub=False, api=False)
        self.pule(self.t0 + 5 * 3600)
        self.paczka_w(self.lane, "ZAD-1")
        folder = self.wynik_limit(self.lane, "ZAD-1", self.t0 + 5 * 3600)
        zapisz(self.lane / "input" / "ZAD-1" / wykonawcy.ZNACZNIK_API, json.dumps({"wykonawca": "api", "pid": 1}))
        stan, nowe = self.przyjmij(folder)
        self.assertEqual((stan["odebrane"], nowe), ([], []))

    def test_brak_wpisu_gdy_paczke_przejmie_subskrypcja(self):
        self.ustaw_wyk(sub=True)
        self.pule(self.t0 + 5 * 3600)
        self.paczka_w(self.lane, "ZAD-1")
        folder = self.wynik_limit(self.lane, "ZAD-1", self.t0 + 5 * 3600)
        stan, nowe = self.przyjmij(folder)
        self.assertEqual((stan["odebrane"], nowe), ([], []))
        # relay nie uruchamia odbior.py co minute dla takiego wyniku
        with mock.patch.object(relay.eksport, "uruchom_w_tle") as tlo:
            self.assertFalse(relay.uruchom_odbior_jesli_trzeba(self.AGENT, self.lane, self.pasy_plik, False, pas={}))
            tlo.assert_not_called()
        # czekaj.py: zapowiedz przejecia zamiast rady "zrob sam"
        czekaj.wypisz_limit("ZAD-1", folder, {"limit": {}}, agent=self.AGENT)
        self.assertIn("Paczka ZAD-1 zostaje w kolejce i ruszy sama: przejmie ja subskrypcja", self.komunikaty[-1])
        self.assertFalse(any("Zlec ja ponownie przez zlec.py" in k for k in self.komunikaty))

    def test_wpis_i_rada_gdy_nikt_nie_przejmie(self):
        self.ustaw_wyk(sub=False, api=False)
        self.pule(self.t0 + 5 * 3600)
        self.paczka_w(self.lane, "ZAD-1")
        folder = self.wynik_limit(self.lane, "ZAD-1", self.t0 + 5 * 3600)
        stan, nowe = self.przyjmij(folder)
        self.assertEqual(stan["odebrane"], [folder.name])
        self.assertEqual([(w["folder"], w["status"]) for w in nowe], [(folder.name, "limit")])
        czekaj.wypisz_limit("ZAD-1", folder, {"limit": {}}, agent=self.AGENT)
        self.assertIn("Zlec ja ponownie przez zlec.py pod nowym ID (inny wykonawca albo po resecie) "
                      "albo zrob sam we wlasnej sesji", self.komunikaty[-1])


class TestProcesWykonawcy(BazaDyspozytora):
    def atrapa_sdk(self, kod=0):
        def _run(cmd, timeout_s=None):
            out = Path(cmd[cmd.index("-o") + 1])
            cwd = Path(cmd[cmd.index("--cwd") + 1])
            if kod == 0:
                zapisz(cwd / "pliki" / "wynik.md", "# Wynik\n")
                out.write_text("Zrobione przez atrape.", encoding="utf-8")
                return 0, json.dumps({"status": "ok", "model": "claude-opus-api", "num_turns": 2, "cost_usd": 0.1,
                                      "session_id": "s1"}), ""
            return kod, "", "blad atrapy"
        return _run

    def test_proces_wykonuje_paczke_bez_powiadomienia_i_zwalnia_miejsce(self):
        self.ustaw_wyk(sub=False, api=True)
        self.paczka_w(self.lane, "ZAD-1")
        wiadra.przepisz_rezerwacje(self.korzen, self.AGENT, "ZAD-1", 50001, wykonawca="api")
        with mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk()), \
                mock.patch.object(czekaj, "dostarcz_wynik") as dostarcz:
            kod = wykonawcy.main(["--wykonaj", self.AGENT, "ZAD-1", "--wykonawca", "api",
                                  "--korzen", str(self.korzen), "--pasy", str(self.pasy_plik)])
        self.assertEqual(kod, 0)
        dostarcz.assert_not_called()
        wynik = czekaj.znajdz_wynik(self.lane, "ZAD-1")
        self.assertEqual(json.loads((wynik / "DONE.json").read_text(encoding="utf-8"))["status"], "ok")
        self.assertFalse((wynik / "POWIADOMIONY").exists())               # wynik zglosi odbior.py (_nowe.json)
        self.assertEqual(self.rezerwacje(), {})
        self.assertFalse((self.lane / "input" / "ZAD-1" / wykonawcy.ZNACZNIK_API).exists())

    def test_nieudany_wykonawca_nie_dostaje_paczki_ponownie(self):
        self.ustaw_wyk(sub=True, api=True, kolejnosc=("api", "subskrypcja", "antigravity"))
        self.zetony(0)
        self.paczka_w(self.lane, "ZAD-1")
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.przekazane(), [(self.AGENT, "ZAD-1", "api")])
        # proces api (tu w tym procesie) nie powiodl sie: porazka zapisana, rezerwacja zwolniona
        with mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk(kod=6)):
            self.assertEqual(wykonawcy.main(["--wykonaj", self.AGENT, "ZAD-1", "--wykonawca", "api",
                                             "--korzen", str(self.korzen), "--pasy", str(self.pasy_plik)]), 1)
        self.assertEqual(wiadra.porazki(self.korzen, self.AGENT, "ZAD-1"), {"api"})
        self.zywe.discard(50001)
        self.zegar[0] += 60
        self.assertEqual(self.bieg(self.AGENT), 0)
        self.assertEqual(self.przekazane()[-1], (self.AGENT, "ZAD-1", "subskrypcja"))
        self.assertTrue((self.lane / "input" / "ZAD-1" / "GOTOWA").is_file())


if __name__ == "__main__":
    unittest.main()
