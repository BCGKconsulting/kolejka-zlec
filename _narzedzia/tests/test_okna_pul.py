"""Testy stanu okien pul Antigravity i automatycznego pingu po resecie.

Wszystkie testy uzywaja atrap zamiast prawdziwego Antigravity / agentapi.
"""
import json
import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pas import RelayTestu, zapisz  # noqa: E402
import okna_pul  # noqa: E402
import relay_antigravity as relay  # noqa: E402


def _iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class BazaOkienPul(RelayTestu):
    """Baza testowa z pasem domyslnym agent_0001 i pomocniczym drugim pasem agent_0015."""

    AGENT = "agent_0001"
    INNY_AGENT = "agent_0015"

    def ustaw_pasy(self, ping_pul=..., bez_repo=True, **pola_cfg):
        self.ustaw()
        if bez_repo:
            self.pas_relay = {"bez_repo": True, "rownolegle": 3}
        self.cfg["pasy"][self.AGENT] = self.pas_relay
        self.cfg["pasy"][self.INNY_AGENT] = {"bez_repo": True, "rownolegle": 3}
        if ping_pul is not ...:
            self.cfg["ping_pul"] = ping_pul
        else:
            self.cfg.pop("ping_pul", None)
        self.cfg.update(pola_cfg)
        self.inny_lane = self.korzen / self.INNY_AGENT
        (self.inny_lane / "input").mkdir(parents=True, exist_ok=True)
        (self.inny_lane / "output").mkdir(parents=True, exist_ok=True)
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))

    def relay_agent(self, agent, *extra):
        return relay.main(["--agent", agent, *extra])

    def paczka_w(self, lane, id_, **pola):
        p = lane / "input" / id_
        zapisz(p / "PACZKA.md", "# P\n" + "".join(f"- **{k}:** {v}\n" for k, v in pola.items()))
        zapisz(p / "GOTOWA", "")
        self.nr += 1
        t = time.time() - 1000 + self.nr
        os.utime(p / "GOTOWA", (t, t))

    def wczytaj_okna(self):
        return json.loads((self.korzen / "_logi" / "okna_pul.json").read_text(encoding="utf-8"))

    def wczytaj_pingi(self):
        plik = self.korzen / "_logi" / "pingi.log"
        if not plik.is_file():
            return []
        return [json.loads(l) for l in plik.read_text(encoding="utf-8").splitlines() if l.strip()]

    def log_relaya(self, agent=None):
        plik = self.korzen / "_logi" / f"relay_{agent or self.AGENT}.log"
        return plik.read_text(encoding="utf-8") if plik.is_file() else ""

    def zapisz_pule(self, dane):
        zapisz(self.korzen / "_logi" / "pule.json", json.dumps(dane))

    def zapisz_okna_plik(self, dane):
        zapisz(self.korzen / "_logi" / "okna_pul.json", json.dumps(dane))

    def swieza_pula(self, teraz, pula="gemini"):
        """Ustawia wskazana pule jako niedawno uzyta, zeby nie uruchamiala pingu z bezczynnosci."""
        return {
            "reset_znany": None,
            "pierwsze_uzycie": _iso(teraz - 3600),
            "reset_spodziewany": _iso(teraz - 3600 + okna_pul.OKNO_TYDZIEN_S),
            "ping": None,
            "ostatnie_uzycie": _iso(teraz - 1800),
        }


class TestPingPoResecie(BazaOkienPul):
    """Punkt 1, 2, 5: ping po uplywie do z pule.json, drugi bieg i inne pasy nie pinguja."""

    def test_po_uplywie_do_jeden_ping_drugi_bieg_i_inne_pasy_nie_pinguja(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        do_iso = _iso(teraz - 120)
        wycz_iso = _iso(teraz - 3 * 24 * 3600)
        self.zapisz_pule({
            "claude": {
                "wyczerpana": wycz_iso,
                "rodzaj": "tydzien",
                "reset": do_iso,
                "do": do_iso,
                "probka": "weekly quota",
                "pas": self.INNY_AGENT,
                "rozmowa": "conv-old",
            },
        })
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(teraz, "gemini")})

        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            # inny pas nic nie robi
            self.assertEqual(self.relay_agent(self.INNY_AGENT), 0)
            self.assertEqual(self.rozmowy, [])

            # pas ping_pul (domyslnie agent_0001) wyzwala dokladnie jeden ping na domyslnym modelu claude
            self.assertEqual(self.relay_agent(self.AGENT), 0)
            self.assertEqual(len(self.rozmowy), 1)
            r = self.rozmowy[0]
            self.assertEqual(r["model"], "claude-sonnet-5-5-high")
            self.assertEqual(r["tekst"], okna_pul.PING_PROMPT)
            self.assertEqual(r["tytul"], "ping puli claude")

            # drugi bieg nie pinguje ponownie
            self.assertEqual(self.relay_agent(self.AGENT), 0)
            self.assertEqual(len(self.rozmowy), 1)

        # stan w okna_pul.json
        okna = self.wczytaj_okna()
        c = okna["claude"]
        self.assertEqual(c["reset_znany"], do_iso)
        self.assertEqual(c["pierwsze_uzycie"], _iso(teraz))
        self.assertEqual(c["reset_spodziewany"], _iso(teraz + okna_pul.OKNO_TYDZIEN_S))
        self.assertEqual(c["ping"], _iso(teraz))
        self.assertEqual(c["ostatnie_uzycie"], _iso(teraz))

        # logi: relay_<pas>.log i _logi/pingi.log; brak wpisu w pula_<pas>.log i brak paczek/wynikow
        log_txt = self.log_relaya()
        self.assertIn("ping puli claude po resecie", log_txt)
        pingi = self.wczytaj_pingi()
        self.assertEqual(len(pingi), 1)
        self.assertEqual(pingi[0]["czas"], _iso(teraz))
        self.assertEqual(pingi[0]["pula"], "claude")
        self.assertEqual(pingi[0]["model"], "claude-sonnet-5-5-high")
        self.assertEqual(pingi[0]["powod"], "reset_znany")
        self.assertEqual(pingi[0]["rozmowa"], "11111111-2222-3333-4444-000000000001")
        self.assertFalse((self.korzen / "_logi" / f"pula_{self.AGENT}.log").exists())
        self.assertEqual(list((self.lane / "input").iterdir()), [])
        self.assertEqual(list((self.lane / "output").iterdir()), [])

    def test_pula_nadal_wyczerpana_nie_pinguje(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(teraz + 3600),
                "do": _iso(teraz + 3600),
            },
            "gemini": {
                "wyczerpana": _iso(teraz - 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(teraz + 7200),
                "do": _iso(teraz + 7200),
            },
        })
        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self.wczytaj_pingi(), [])


class TestPrawdziwaPaczkaPrzedPingiem(BazaOkienPul):
    """Punkt 3: prawdziwa paczka przed pingiem zapisuje pierwsze_uzycie i znosi potrzebe pingu."""

    def test_paczka_na_innym_pasie_przed_pingiem_zapisuje_pierwsze_uzycie_i_brak_pingu(self):
        self.ustaw_pasy()
        t_reset = datetime(2026, 12, 1, 10, 0, 0).timestamp()
        t_paczka = t_reset + 60
        t_ping = t_reset + 300
        self.zapisz_pule({
            "gemini": {
                "wyczerpana": _iso(t_reset - 4 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(t_reset),
                "do": _iso(t_reset),
            },
        })
        self.zapisz_okna_plik({"claude": self.swieza_pula(t_ping, "claude"), "gemini": {}})
        self.paczka_w(self.inny_lane, "ZAD-10", Model="neon-high", Typ="dokument")

        with mock.patch.object(relay.time, "time", return_value=t_paczka), \
                mock.patch.object(okna_pul.time, "time", return_value=t_paczka):
            self.assertEqual(self.relay_agent(self.INNY_AGENT), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-10", self.rozmowy[0]["tekst"])

        okna = self.wczytaj_okna()
        self.assertEqual(okna["gemini"]["reset_znany"], _iso(t_reset))
        self.assertEqual(okna["gemini"]["pierwsze_uzycie"], _iso(t_paczka))
        self.assertEqual(okna["gemini"]["reset_spodziewany"], _iso(t_paczka + okna_pul.OKNO_TYDZIEN_S))
        self.assertIsNone(okna["gemini"]["ping"])

        # pas ping_pul nie wysyla juz pingu dla gemini
        with mock.patch.object(relay.time, "time", return_value=t_ping), \
                mock.patch.object(okna_pul.time, "time", return_value=t_ping):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self.wczytaj_pingi(), [])

    def test_paczka_w_tym_samym_biegu_pasa_ping_pul_bez_zbednego_pingu(self):
        self.ustaw_pasy()
        t_reset = datetime(2026, 12, 1, 10, 0, 0).timestamp()
        t_bieg = t_reset + 60
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(t_reset - 4 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(t_reset),
                "do": _iso(t_reset),
            },
        })
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(t_bieg, "gemini")})
        self.paczka_w(self.lane, "ZAD-11", Model="sonnet", Typ="dokument")

        with mock.patch.object(relay.time, "time", return_value=t_bieg), \
                mock.patch.object(okna_pul.time, "time", return_value=t_bieg):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-11", self.rozmowy[0]["tekst"])
        self.assertEqual(self.wczytaj_pingi(), [])
        okna = self.wczytaj_okna()
        self.assertEqual(okna["claude"]["pierwsze_uzycie"], _iso(t_bieg))
        self.assertIsNone(okna["claude"]["ping"])


class TestResetSpodziewany(BazaOkienPul):
    """Punkt 1 i 2: reset_spodziewany = pierwsze_uzycie + 7 dni i ping po jego uplywie."""

    def test_wyliczenie_reset_spodziewany_i_ping_po_7_dniach(self):
        self.ustaw_pasy()
        t0 = datetime(2026, 12, 1, 16, 13, 0).timestamp()
        t_druga = t0 + 3 * 3600
        t_przed = t0 + okna_pul.OKNO_TYDZIEN_S - 60
        t_po = t0 + okna_pul.OKNO_TYDZIEN_S + 60

        self.zapisz_okna_plik({"claude": self.swieza_pula(t_po, "claude"), "gemini": {}})
        self.paczka_w(self.inny_lane, "ZAD-20", Model="neon-high", Typ="dokument")

        with mock.patch.object(relay.time, "time", return_value=t0), \
                mock.patch.object(okna_pul.time, "time", return_value=t0):
            self.assertEqual(self.relay_agent(self.INNY_AGENT), 0)

        okna = self.wczytaj_okna()
        oczek_reset = _iso(t0 + 7 * 24 * 3600)
        self.assertEqual(okna["gemini"]["pierwsze_uzycie"], _iso(t0))
        self.assertEqual(okna["gemini"]["reset_spodziewany"], oczek_reset)

        # druga paczka w tym samym oknie nie nadpisuje pierwsze_uzycie ani reset_spodziewany
        zapisz(self.inny_lane / "output" / "ZAD-20_2026-12-01" / "DONE.json", "{}")
        self.paczka_w(self.inny_lane, "ZAD-21", Model="neon-high", Typ="dokument")
        with mock.patch.object(relay.time, "time", return_value=t_druga), \
                mock.patch.object(okna_pul.time, "time", return_value=t_druga):
            self.assertEqual(self.relay_agent(self.INNY_AGENT), 0)
        okna2 = self.wczytaj_okna()
        self.assertEqual(okna2["gemini"]["pierwsze_uzycie"], _iso(t0))
        self.assertEqual(okna2["gemini"]["reset_spodziewany"], oczek_reset)
        self.assertEqual(okna2["gemini"]["ostatnie_uzycie"], _iso(t_druga))

        # chwile przed uplywem 7 dni (przy swiezym ostatnim uzyciu): brak pingu
        okna2["gemini"]["ostatnie_uzycie"] = _iso(t_przed - 3600)
        okna2["claude"] = self.swieza_pula(t_przed, "claude")
        self.zapisz_okna_plik(okna2)
        with mock.patch.object(relay.time, "time", return_value=t_przed), \
                mock.patch.object(okna_pul.time, "time", return_value=t_przed):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.wczytaj_pingi(), [])

        # po uplywie 7 dni: ping z powodem reset_spodziewany i nowe okno + 7 dni
        okna2["claude"] = self.swieza_pula(t_po, "claude")
        self.zapisz_okna_plik(okna2)
        with mock.patch.object(relay.time, "time", return_value=t_po), \
                mock.patch.object(okna_pul.time, "time", return_value=t_po):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
            self.assertEqual(self.relay_agent(self.AGENT), 0)  # drugi bieg nie pinguje

        pingi = self.wczytaj_pingi()
        self.assertEqual(len(pingi), 1)
        self.assertEqual(pingi[0]["pula"], "gemini")
        self.assertEqual(pingi[0]["model"], "gemini-4-neon-high")
        self.assertEqual(pingi[0]["powod"], "reset_spodziewany")
        okna3 = self.wczytaj_okna()
        self.assertEqual(okna3["gemini"]["pierwsze_uzycie"], _iso(t_po))
        self.assertEqual(okna3["gemini"]["reset_spodziewany"], _iso(t_po + okna_pul.OKNO_TYDZIEN_S))
        self.assertEqual(okna3["gemini"]["ping"], _iso(t_po))


class TestPodtrzymanie12h(BazaOkienPul):
    """Punkt 2a: ping po 12 h bezczynnosci niezaleznie od wyliczen, z uwzglednieniem pula_<pas>.log."""

    def test_stala_ping_bezcynnosc_s_ma_12_godzin(self):
        self.assertEqual(okna_pul.PING_BEZCZYNNOSC_S, 12 * 3600)
        self.assertEqual(relay.PING_BEZCZYNNOSC_S, 12 * 3600)

    def test_ping_po_12h_bezczynnosci_nie_nadpisuje_pierwsze_uzycie(self):
        self.ustaw_pasy()
        t_start = datetime(2026, 12, 1, 8, 0, 0).timestamp()
        t_11h = t_start + 11 * 3600
        t_12h = t_start + 12 * 3600 + 60
        t_13h = t_12h + 3600

        stan_g = {
            "reset_znany": None,
            "pierwsze_uzycie": _iso(t_start),
            "reset_spodziewany": _iso(t_start + okna_pul.OKNO_TYDZIEN_S),
            "ping": None,
            "ostatnie_uzycie": _iso(t_start),
        }
        self.zapisz_okna_plik({"claude": self.swieza_pula(t_11h, "claude"), "gemini": stan_g})

        # po 11 h: brak pingu
        with mock.patch.object(relay.time, "time", return_value=t_11h), \
                mock.patch.object(okna_pul.time, "time", return_value=t_11h):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.wczytaj_pingi(), [])

        # po 12 h 1 min: ping podtrzymujacy (bezcynnosc), ale pierwsze_uzycie zostaje z t_start
        okna_tmp = self.wczytaj_okna()
        okna_tmp["claude"] = self.swieza_pula(t_12h, "claude")
        self.zapisz_okna_plik(okna_tmp)
        with mock.patch.object(relay.time, "time", return_value=t_12h), \
                mock.patch.object(okna_pul.time, "time", return_value=t_12h):
            self.assertEqual(self.relay_agent(self.AGENT), 0)

        pingi = self.wczytaj_pingi()
        self.assertEqual(len(pingi), 1)
        self.assertEqual(pingi[0]["pula"], "gemini")
        self.assertEqual(pingi[0]["powod"], "bezcynnosc")
        okna_po = self.wczytaj_okna()
        self.assertEqual(okna_po["gemini"]["pierwsze_uzycie"], _iso(t_start))
        self.assertEqual(okna_po["gemini"]["reset_spodziewany"], _iso(t_start + okna_pul.OKNO_TYDZIEN_S))
        self.assertEqual(okna_po["gemini"]["ping"], _iso(t_12h))
        self.assertEqual(okna_po["gemini"]["ostatnie_uzycie"], _iso(t_12h))

        # 1 h po pingu: brak kolejnego pingu
        okna_po["claude"] = self.swieza_pula(t_13h, "claude")
        self.zapisz_okna_plik(okna_po)
        with mock.patch.object(relay.time, "time", return_value=t_13h), \
                mock.patch.object(okna_pul.time, "time", return_value=t_13h):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(len(self.wczytaj_pingi()), 1)

    def test_pula_log_innego_pasa_chroni_przed_pingiem_a_wpis_api_nie(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 20, 0, 0).timestamp()
        # agent_0015 mial rozmowe Gemini Antigravity 2 h temu -> brak pingu dla gemini
        # agent_0015 mial tylko bieg API na claude 1 h temu -> nie liczy sie do puli Antigravity -> ping dla claude
        wpisy = [
            json.dumps({
                "czas": _iso(teraz - 2 * 3600),
                "wykonawca": "antigravity",
                "model": "gemini-4-neon-high",
                "start": teraz - 2 * 3600 - 300,
                "paczki": ["ZAD-1"],
            }),
            json.dumps({
                "czas": _iso(teraz - 3600),
                "wykonawca": "api",
                "model": "sonnet",
                "paczki": ["ZAD-2"],
            }),
        ]
        zapisz(self.korzen / "_logi" / f"pula_{self.INNY_AGENT}.log", "\n".join(wpisy) + "\n")

        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)

        pingi = self.wczytaj_pingi()
        self.assertEqual(len(pingi), 1)
        self.assertEqual(pingi[0]["pula"], "claude")
        self.assertEqual(pingi[0]["powod"], "bezcynnosc")


class TestLimit5hWylacznikIBlokada(BazaOkienPul):
    """Punkt 4, 6 oraz blokada przed rownoleglym pingiem, dry-run i blad agentapi."""

    def test_limit_5h_nie_wywoluje_pingu(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 5 * 3600 - 60),
                "rodzaj": "5h",
                "reset": _iso(teraz - 60),
                "do": _iso(teraz - 60),
                "probka": "5-hour quota",
            },
            "gemini": {
                "rodzaj": "5h",
                "reset": _iso(teraz - 120),
                "do": _iso(teraz - 120),
            },
        })

        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self.wczytaj_pingi(), [])
        self.assertFalse((self.korzen / "_logi" / "okna_pul.json").exists())

    def test_wylacznik_ping_pul_false_oraz_inny_pas_w_pasy_json(self):
        self.ustaw_pasy(ping_pul=False)
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 3 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(teraz - 60),
                "do": _iso(teraz - 60),
            },
        })
        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
            self.assertEqual(self.relay_agent(self.INNY_AGENT), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self.wczytaj_pingi(), [])

        # wskazanie innego pasa w pasy.json: ping_pul = agent_0015
        self.cfg["ping_pul"] = self.INNY_AGENT
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(teraz, "gemini")})
        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
            self.assertEqual(self.rozmowy, [])
            self.assertEqual(self.relay_agent(self.INNY_AGENT), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self.wczytaj_pingi()[0]["pas"], self.INNY_AGENT)

    def test_blokada_przed_rownoleglym_podwojnym_pingiem(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 3 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(teraz - 60),
                "do": _iso(teraz - 60),
            },
        })
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(teraz, "gemini")})

        w_trakcie = threading.Event()
        pusc = threading.Event()
        wywolania = []

        def wolny_ping(exe, model, tytul, tekst):
            wywolania.append((model, tytul, tekst))
            w_trakcie.set()
            pusc.wait(timeout=5)
            return 0, json.dumps({"conversationId": "aaaaaaaa-bbbb-cccc-dddd-000000000001"}), ""

        pasy_sc = self.korzen / "_narzedzia" / "pasy.json"
        wyn1 = []
        wyn2 = []

        def watek1():
            wyn1.extend(okna_pul.sprawdz_i_pinguj(
                self.korzen, self.AGENT, pasy_sc, "agentapi", wolny_ping, relay.log, teraz=teraz,
            ))

        t1 = threading.Thread(target=watek1)
        t1.start()
        self.assertTrue(w_trakcie.wait(timeout=5))
        # rownolegly bieg w czasie trwania pingu zostaje pominiety przez ping_pul.lock
        wyn2.extend(okna_pul.sprawdz_i_pinguj(
            self.korzen, self.AGENT, pasy_sc, "agentapi", wolny_ping, relay.log, teraz=teraz,
        ))
        pusc.set()
        t1.join(timeout=5)

        self.assertEqual(len(wywolania), 1)
        self.assertEqual(len(wyn1), 1)
        self.assertEqual(wyn2, [])
        self.assertFalse(okna_pul.plik_blokady_pingu(self.korzen).exists())

    def test_dry_run_i_blad_agentapi(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 3 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(teraz - 60),
                "do": _iso(teraz - 60),
            },
        })
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(teraz, "gemini")})

        # dry-run niczego nie wysyla ani nie zapisuje do pingi.log
        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT, "--dry-run"), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self.wczytaj_pingi(), [])
        self.assertIn("[dry-run] ping puli claude po resecie", self.log_relaya())

        # blad agentapi nie zapisuje pingu, wiec kolejny bieg moze ponowic
        with mock.patch.object(relay, "uruchom_rozmowe", return_value=(1, "", "err")), \
                mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.wczytaj_pingi(), [])
        self.assertIn("ping puli claude nieudany", self.log_relaya())

    def test_pula_log_po_resecie_uzupelnia_pierwsze_uzycie_bez_pingu(self):
        self.ustaw_pasy()
        t_reset = datetime(2026, 12, 1, 10, 0, 0).timestamp()
        t_uzycie = t_reset + 180
        t_bieg = t_reset + 600
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(t_reset - 3 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(t_reset),
                "do": _iso(t_reset),
            },
        })
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(t_bieg, "gemini")})
        zapisz(
            self.korzen / "_logi" / f"pula_{self.INNY_AGENT}.log",
            json.dumps({
                "czas": _iso(t_uzycie + 60),
                "wykonawca": "antigravity",
                "model": "claude-sonnet-5-5-high",
                "start": t_uzycie,
                "paczki": ["ZAD-77"],
            }) + "\n",
        )
        with mock.patch.object(relay.time, "time", return_value=t_bieg), \
                mock.patch.object(okna_pul.time, "time", return_value=t_bieg):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.rozmowy, [])
        self.assertEqual(self.wczytaj_pingi(), [])
        okna = self.wczytaj_okna()
        self.assertEqual(okna["claude"]["reset_znany"], _iso(t_reset))
        self.assertEqual(okna["claude"]["pierwsze_uzycie"], _iso(t_uzycie))
        self.assertEqual(okna["claude"]["reset_spodziewany"], _iso(t_uzycie + okna_pul.OKNO_TYDZIEN_S))

    def test_limit_nieznany_i_martwa_blokada_pingu(self):
        self.ustaw_pasy()
        teraz = datetime(2026, 12, 1, 16, 0, 0).timestamp()
        # limit nieznany (30 min ponowienia) nie jest resetem tygodniowym -> brak pingu
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 35 * 60),
                "rodzaj": "nieznany",
                "reset": None,
                "do": _iso(teraz - 5 * 60),
            },
        })
        self.zapisz_okna_plik({"claude": {}, "gemini": self.swieza_pula(teraz, "gemini")})
        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(self.rozmowy, [])

        # martwa blokada ping_pul.lock starsza niz PING_BLOKADA_MAX_S jest przejmowana
        self.zapisz_pule({
            "claude": {
                "wyczerpana": _iso(teraz - 3 * 24 * 3600),
                "rodzaj": "tydzien",
                "reset": _iso(teraz - 60),
                "do": _iso(teraz - 60),
            },
        })
        lock = okna_pul.plik_blokady_pingu(self.korzen)
        zapisz(lock, "99999:1:1")
        stary = teraz - okna_pul.PING_BLOKADA_MAX_S - 60
        os.utime(lock, (stary, stary))
        with mock.patch.object(relay.time, "time", return_value=teraz), \
                mock.patch.object(okna_pul.time, "time", return_value=teraz):
            self.assertEqual(self.relay_agent(self.AGENT), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()
