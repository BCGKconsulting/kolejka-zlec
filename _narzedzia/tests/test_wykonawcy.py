"""Testy jednostkowe wykonawcow paczek (wykonawcy.py, zlec.py, czekaj.py, relay, uzycie.py).

Zaden test nie wywoluje prawdziwego API ani Antigravity: sdk_run jest zastapione atrapa (funkcja albo skrypt).
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pas import BazaTestu, RelayTestu, commit, git, szablon_paczki, zapisz  # noqa: E402
import czekaj  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import uzycie  # noqa: E402
import wykonawcy  # noqa: E402
import zlec  # noqa: E402


FAKE_SDK_SCRIPT = '''\
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
def arg(nazwa):
    return args[args.index(nazwa) + 1] if nazwa in args else None

cwd = Path(arg("--cwd"))
out_plik = Path(arg("-o"))
model = arg("-m")
(cwd / "pliki").mkdir(parents=True, exist_ok=True)
(cwd / "pliki" / "wynik.md").write_text("wynik z procesu atrapy\\n", encoding="utf-8")
out_plik.write_text("Podsumowanie z podprocesu atrapy.", encoding="utf-8")
print(json.dumps({
    "out": str(out_plik),
    "status": "ok",
    "model": f"claude-{model}-test",
    "num_turns": 3,
    "cost_usd": 0.1234,
    "session_id": "sess-sub-1",
}))
'''


def _arg(cmd, nazwa):
    return cmd[cmd.index(nazwa) + 1] if nazwa in cmd else None


class TestKonfiguracjaIModel(unittest.TestCase):
    """Konfiguracja wykonawcy.json, kolejnosc, subskrypcja, wybor modelu i limitu USD."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wyk_cfg_"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_brak_pliku_daje_wartosci_domyslne(self):
        cfg = wykonawcy.wczytaj_konfiguracje(korzen=self.tmp)
        self.assertEqual(cfg["kolejnosc"], ["subskrypcja", "antigravity", "api"])
        self.assertEqual(cfg["wlaczone"], {"antigravity": True, "subskrypcja": False, "api": True})
        self.assertEqual(cfg["api"], {"model_domyslny": "opus", "max_usd": 20, "max_tur": 200, "terminal": "zawsze"})
        self.assertEqual(cfg["subskrypcja"]["terminal"], "zawsze")

    def test_plik_wykonawcy_json_w_narzedziach(self):
        # struktura pliku, nie biezacy stan: wlaczone.subskrypcja i konto zmienia przelacznik.py
        dane = json.loads((KOD / "wykonawcy.example.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(sorted(dane["kolejnosc"]), ["antigravity", "api", "subskrypcja"])
        self.assertEqual(sorted(dane["wlaczone"]), ["antigravity", "api", "subskrypcja"])
        for wartosc in dane["wlaczone"].values():
            self.assertIsInstance(wartosc, bool)
        api = dane["api"]
        self.assertIn(api["model_domyslny"], wykonawcy.API_DOZWOLONE_MODELE)
        self.assertIsInstance(api["max_usd"], (int, float))
        self.assertGreater(api["max_usd"], 0)
        self.assertIsInstance(api["max_tur"], int)
        self.assertGreater(api["max_tur"], 0)
        self.assertIn(api["terminal"], wykonawcy.TERMINAL_TRYBY)
        self.assertIn(dane["subskrypcja"]["terminal"], wykonawcy.TERMINAL_TRYBY)
        # plik wczytuje sie bez cichego powrotu do wartosci domyslnych
        cfg = wykonawcy.wczytaj_konfiguracje(sciezka=KOD / "wykonawcy.example.json")
        self.assertEqual(cfg["kolejnosc"], dane["kolejnosc"])
        self.assertEqual(cfg["wlaczone"], dane["wlaczone"])
        for klucz in wykonawcy.DOMYSLNA_KONFIGURACJA["api"]:
            self.assertEqual(cfg["api"][klucz], api[klucz], klucz)

    def test_domyslna_konfiguracja(self):
        dom = wykonawcy.DOMYSLNA_KONFIGURACJA
        self.assertEqual(dom["kolejnosc"], ["subskrypcja", "antigravity", "api"])
        self.assertEqual(dom["wlaczone"], {"antigravity": True, "subskrypcja": False, "api": True})
        self.assertEqual(dom["api"], {"model_domyslny": "opus", "max_usd": 20, "max_tur": 200, "terminal": "zawsze"})
        self.assertEqual(dom["subskrypcja"]["terminal"], "zawsze")

    def test_wybor_modelu_opus_domyslnie_sonnet_na_zamowienie(self):
        self.assertEqual(wykonawcy.wybierz_model_api("# P\n- **Typ:** dokument\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** neon-high\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** haiku\n"), "opus")
        # komentarz szablonu po myslniku wspomina Sonnet i opus-high, ale nie zamawia modelu
        szablon = szablon_paczki()
        self.assertEqual(wykonawcy.wybierz_model_api(szablon), "opus")
        # jawne zamowienie sonnet albo opus wygrywa z model_domyslny
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** sonnet\n"), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** sonnet-high\n"), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** claude-sonnet-5-5\n"), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** opus\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** opus-high\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** claude-opus-5-5-max\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** opus\n", {"model_domyslny": "sonnet"}), "opus")

    def test_model_domyslny_api_sonnet_z_konfiguracji_respektowany(self):
        cfg_plik = self.tmp / "wykonawcy_model.json"
        cfg_plik.write_text(json.dumps({"api": {"model_domyslny": "sonnet"}}), encoding="utf-8")
        cfg = wykonawcy.wczytaj_konfiguracje(sciezka=cfg_plik)
        self.assertEqual(cfg["api"]["model_domyslny"], "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_api("# P\n- **Typ:** dokument\n", cfg["api"]), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** neon-high\n", cfg["api"]), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_api("- **Model:** opus-high\n", cfg["api"]), "opus")
        # niedozwolona wartosc w konfiguracji = opus
        cfg_plik.write_text(json.dumps({"api": {"model_domyslny": "haiku"}}), encoding="utf-8")
        cfg2 = wykonawcy.wczytaj_konfiguracje(sciezka=cfg_plik)
        self.assertEqual(cfg2["api"]["model_domyslny"], "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("# P\n", cfg2["api"]), "opus")
        self.assertEqual(wykonawcy.wybierz_model_api("# P\n", {"model_domyslny": "fable"}), "opus")

    def test_terminal_klucz_konfiguracji(self):
        cfg_plik = self.tmp / "wykonawcy_terminal.json"
        cfg_plik.write_text(json.dumps({"api": {"terminal": "repo"}, "subskrypcja": {"terminal": "REPO"}}),
                            encoding="utf-8")
        cfg = wykonawcy.wczytaj_konfiguracje(sciezka=cfg_plik)
        self.assertEqual((cfg["api"]["terminal"], cfg["subskrypcja"]["terminal"]), ("repo", "repo"))
        # nieznana wartosc = zawsze
        cfg_plik.write_text(json.dumps({"api": {"terminal": "nigdy"}, "subskrypcja": {"terminal": 1}}),
                            encoding="utf-8")
        cfg2 = wykonawcy.wczytaj_konfiguracje(sciezka=cfg_plik)
        self.assertEqual((cfg2["api"]["terminal"], cfg2["subskrypcja"]["terminal"]), ("zawsze", "zawsze"))
        self.assertTrue(wykonawcy.czy_terminal({"repo": False}, {"terminal": "zawsze"}))
        self.assertTrue(wykonawcy.czy_terminal({"repo": False}, {}))
        self.assertFalse(wykonawcy.czy_terminal({"repo": False}, {"terminal": "repo"}))
        self.assertTrue(wykonawcy.czy_terminal({"repo": True}, {"terminal": "repo"}))

    def test_max_usd_walidacja_i_domyslne(self):
        self.assertEqual(wykonawcy.wybierz_max_usd(), 20.0)
        self.assertEqual(wykonawcy.wybierz_max_usd(None, {}), 20.0)
        self.assertEqual(wykonawcy.wybierz_max_usd(None, {"max_usd": 0}), 20.0)
        self.assertEqual(wykonawcy.wybierz_max_usd(None, {"max_usd": 7}), 7.0)
        self.assertEqual(wykonawcy.wybierz_max_usd(None, {"max_usd": 50}), 20.0)
        self.assertEqual(wykonawcy.wybierz_max_usd(12.5, {"max_usd": 20}), 12.5)
        for zla in (0, -1, 20.1, 100):
            with self.assertRaises(ValueError):
                wykonawcy.wybierz_max_usd(zla)

    def test_max_tur_domyslne_i_przycinanie(self):
        self.assertEqual(wykonawcy.wybierz_max_tur(), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({}), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": 120}), 120)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": 200}), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": 350}), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": 0}), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": -5}), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": "abc"}), 200)
        self.assertEqual(wykonawcy.wybierz_max_tur({"max_tur": True}), 200)

        cfg_plik = self.tmp / "wykonawcy_tur.json"
        cfg_plik.write_text(json.dumps({"api": {"max_tur": 500}}), encoding="utf-8")
        cfg = wykonawcy.wczytaj_konfiguracje(sciezka=cfg_plik)
        self.assertEqual(cfg["api"]["max_tur"], 200)

        cfg_plik.write_text(json.dumps({"api": {"max_tur": 120}}), encoding="utf-8")
        cfg2 = wykonawcy.wczytaj_konfiguracje(sciezka=cfg_plik)
        self.assertEqual(cfg2["api"]["max_tur"], 120)

    def test_numer_zadania_task_z_id(self):
        self.assertEqual(wykonawcy.numer_zadania("ZAD-966-aa"), "ZAD-966")
        self.assertEqual(wykonawcy.numer_zadania("ZAD-42"), "ZAD-42")
        self.assertIsNone(wykonawcy.numer_zadania("zadanie-1"))
        self.assertIsNone(wykonawcy.numer_zadania("bez_numeru"))


class TestWykonawcyZlec(BazaTestu):
    """Przelaczanie zlec.py na API (kod 4 i 5), kod 7, siec, model, opcje --wykonawca i --max-usd."""

    AGENT_REPO = "agent_0015"
    AGENT_DOK = "agent_0027"

    def setUp(self):
        super().setUp()
        for agent in (self.AGENT_REPO, self.AGENT_DOK):
            (self.korzen / agent / "input").mkdir(parents=True, exist_ok=True)
            (self.korzen / agent / "output").mkdir(parents=True, exist_ok=True)
            zapisz(self.korzen / agent / "relay.puls", "2026-12-01T10:00:00\n")
        self.cfg["pasy"][self.AGENT_REPO] = {
            "zrodlo": str(self.zrodlo),
            "galaz": "main",
            "wyklucz": ["jobs/bank/"],
            "bramka": {"polecenia": []},
        }
        self.cfg["pasy"][self.AGENT_DOK] = {"bez_repo": True}
        self.cfg["model_domyslny"] = {"kod": "sonnet", "recenzja": "sonnet", "dokument": "sonnet"}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")

        self.tlo = []
        self.komunikaty = []
        self.wywolania_sdk = []
        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen),
            (czekaj, "PASY", self.cfg_plik),
            (czekaj, "CO_ILE_S", 0),
            (wykonawcy, "KORZEN", self.korzen),
            (wykonawcy, "WYKONAWCY_PLIK", None),
            (relay, "KORZEN", self.korzen),
            (czekaj.eksport, "uruchom_w_tle", self.tlo.append),
            (zlec.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def ustaw_wykonawcow(self, dane):
        zapisz(self.korzen / "_narzedzia" / "wykonawcy.json", json.dumps(dane))

    def atrapa_sdk_ok(self, kod=0, koszt=0.25, tury=4, zapisz_pliki=True, modyfikuj_repo=False):
        def _run(cmd, timeout_s=None):
            prompt_plik = Path(_arg(cmd, "--prompt-file"))
            prompt_tresc = prompt_plik.read_text(encoding="utf-8")
            cwd = Path(_arg(cmd, "--cwd"))
            out_plik = Path(_arg(cmd, "-o"))
            model = _arg(cmd, "-m")
            self.wywolania_sdk.append({
                "cmd": list(cmd),
                "prompt": prompt_tresc,
                "cwd": cwd,
                "model": model,
                "timeout_s": timeout_s,
            })
            if zapisz_pliki:
                if modyfikuj_repo:
                    zapisz(cwd / "src" / "app.py", "print('zmienione przez api')\n")
                else:
                    zapisz(cwd / "pliki" / "analiza.md", "# Analiza\nGotowe.\n")
            out_plik.write_text("Zrobiono przez atrape sdk_run.", encoding="utf-8")
            status = "ok" if kod == 0 else "error_max_budget_usd"
            stdout = json.dumps({
                "out": str(out_plik),
                "status": status,
                "model": f"claude-{model}-api",
                "num_turns": tury,
                "cost_usd": koszt,
                "session_id": "sess-1",
            })
            return kod, stdout, ""
        return _run

    def test_kod_4_z_wlaczonym_api_wykonuje_paczke_i_wypisuje_wykonawce(self):
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok(koszt=0.42)):
            kod = zlec.main([self.AGENT_DOK, "ZAD-101-a", "--cel", "Zrob analize"])
        self.assertEqual(kod, 0)
        self.assertEqual(len(self.wywolania_sdk), 1)
        w = self.wywolania_sdk[0]
        self.assertEqual(w["model"], "opus")
        self.assertEqual(_arg(w["cmd"], "--agent"), self.AGENT_DOK)
        self.assertEqual(_arg(w["cmd"], "--task"), "ZAD-101")
        self.assertEqual(_arg(w["cmd"], "--max-usd"), "20")
        self.assertEqual(_arg(w["cmd"], "--max-turns"), "200")
        self.assertNotIn("--allow-web", w["cmd"])
        self.assertIn("=== INSTRUKCJA.md ===", w["prompt"])
        self.assertIn("=== PACZKA.md ===", w["prompt"])
        self.assertIn("Zrob analize", w["prompt"])

        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-101-a")
        self.assertIsNotNone(wynik)
        done = json.loads((wynik / "DONE.json").read_text(encoding="utf-8"))
        self.assertEqual((done["id"], done["status"], done["baza"]), ("ZAD-101-a", "ok", None))
        self.assertTrue((wynik / "RAPORT.md").is_file())
        self.assertTrue((wynik / "pliki" / "analiza.md").is_file())
        self.assertTrue((wynik / "POWIADOMIONY").is_file())
        mj = json.loads((wynik / "MODEL.json").read_text(encoding="utf-8"))
        self.assertEqual(mj["wykonawca"], "api")
        self.assertEqual(mj["zamowiony"], "opus")
        self.assertAlmostEqual(mj["koszt_usd"], 0.42)

        log_linie = (self.korzen / "_logi" / f"pula_{self.AGENT_DOK}.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log_linie), 1)
        wpis = json.loads(log_linie[0])
        self.assertEqual(wpis["wykonawca"], "api")
        self.assertEqual(wpis["model"], "opus")
        self.assertAlmostEqual(wpis["koszt_usd"], 0.42)
        self.assertEqual(wpis["paczki"], ["ZAD-101-a"])

        self.assertTrue(any("wykonawca: api (opus), powod: kolejka nie odbiera" in k for k in self.komunikaty),
                        self.komunikaty)
        # znacznik przejecia posprzatany po zakonczeniu
        self.assertFalse((self.korzen / self.AGENT_DOK / "input" / "ZAD-101-a" / wykonawcy.ZNACZNIK_API).exists())

    def test_kod_5_z_wlaczonym_api_przenosi_limit_i_wykonuje_paczke(self):
        # symulacja: relay zapisal wynik ze statusem limit (jak przy kodzie 5)
        def _czekaj_limit(agent, id_, _timeout, nastepny=None):
            d = self.korzen / agent / "output" / f"{id_}_2026-12-01"
            d.mkdir(parents=True, exist_ok=True)
            zapisz(d / "RAPORT.md", "# Limit\n")
            zapisz(d / "DONE.json", json.dumps({"id": id_, "status": "limit", "model": "relay"}))
            return 5

        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=_czekaj_limit), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok(koszt=0.31)):
            kod = zlec.main([self.AGENT_DOK, "ZAD-102", "--cel", "Po limicie pul"])
        self.assertEqual(kod, 0)
        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-102")
        done = json.loads((wynik / "DONE.json").read_text(encoding="utf-8"))
        self.assertEqual(done["status"], "ok")
        # poprzedni folder limitu zostal przeniesiony do output/_limit
        limity = list((self.korzen / self.AGENT_DOK / "output" / "_limit").glob("ZAD-102_*"))
        self.assertEqual(len(limity), 1)
        self.assertTrue(any("wykonawca: api (opus), powod: wyczerpane limity Antigravity" in k
                            for k in self.komunikaty), self.komunikaty)

    def test_rada_zrob_sam_po_limicie_tylko_bez_nastepnego_wykonawcy(self):
        prawdziwe_czekaj = czekaj.czekaj

        def _czekaj_z_limitem(agent, id_, timeout, nastepny=None):
            # relay zapisal wynik ze statusem limit; dalej dziala prawdziwe czekaj.czekaj (kod 5)
            d = self.korzen / agent / "output" / f"{id_}_2026-12-01"
            zapisz(d / "RAPORT.md", "# Limit\n")
            zapisz(d / "DONE.json", json.dumps({"id": id_, "status": "limit", "model": "relay"}))
            # relay zapisuje limit tylko przy obu pulach wyczerpanych dluzej niz max_czekanie_min
            # (inaczej rada "zrob sam" nie pada, bo paczke przejmie Antigravity po resecie)
            do = datetime.fromtimestamp(datetime.now().timestamp() + 5 * 3600).isoformat(timespec="seconds")
            zapisz(self.korzen / "_logi" / "pule.json", json.dumps({p: {"rodzaj": "5h", "reset": do, "do": do}
                                                                    for p in ("gemini", "claude")}))
            return prawdziwe_czekaj(agent, id_, timeout, nastepny=nastepny)

        def _rady():
            return [k for k in self.komunikaty
                    if "Zlec ja ponownie przez zlec.py pod nowym ID (inny wykonawca albo po resecie) "
                       "albo zrob sam we wlasnej sesji" in k]

        # 1) api po Antigravity wykonuje paczke: brak rady, jest zapowiedz przejecia
        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=_czekaj_z_limitem), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-111", "--cel", "Limit i api"]), 0)
        self.assertEqual(_rady(), [], self.komunikaty)
        self.assertIn("Paczka ZAD-111 niewykonana w Antigravity; przejmie ja wykonawca api.", self.komunikaty)
        self.assertTrue(any("wykonawca: przejscie na api" in k for k in self.komunikaty))

        # 2) api nie powiodlo sie: rada raz, na koncu, po bledzie api
        (self.korzen / "_logi" / "pule.json").unlink()        # pule wrocily: zlec.py znowu zaczyna od Antigravity
        self.komunikaty.clear()
        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=_czekaj_z_limitem), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", return_value=(6, "", "brak klucza")):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-112", "--cel", "Limit i blad api"]), 5)
        self.assertEqual(len(_rady()), 1, self.komunikaty)
        self.assertEqual(self.komunikaty[-1], _rady()[0])
        self.assertTrue(any("wykonawca api nie powiodl sie" in k for k in self.komunikaty))

        # 3) brak nastepnego wykonawcy (api wylaczone): rada jak dotad, z czekaj.py
        self.ustaw_wykonawcow({"wlaczone": {"antigravity": True, "subskrypcja": False, "api": False}})
        (self.korzen / "_logi" / "pule.json").unlink()
        self.komunikaty.clear()
        with mock.patch.object(zlec.czekaj, "czekaj", side_effect=_czekaj_z_limitem), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-113", "--cel", "Limit bez api"]), 5)
            atrapa_sdk.assert_not_called()
        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-113")
        self.assertEqual(_rady(), [f"Paczka ZAD-113 niewykonana. Zlec ja ponownie przez zlec.py pod nowym ID "
                                   f"(inny wykonawca albo po resecie) albo zrob sam we wlasnej sesji; "
                                   f"szczegoly: {wynik / 'RAPORT.md'}."])
        self.assertFalse(any("przejscie na" in k for k in self.komunikaty))

    def test_api_wylaczone_zwraca_kody_4_i_5_jak_dzis(self):
        self.ustaw_wykonawcow({
            "kolejnosc": ["antigravity", "subskrypcja", "api"],
            "wlaczone": {"antigravity": True, "subskrypcja": False, "api": False},
        })
        with mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            with mock.patch.object(zlec.czekaj, "czekaj", return_value=4):
                self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-201", "--cel", "Test 4"]), 4)
            with mock.patch.object(zlec.czekaj, "czekaj", return_value=5):
                self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-202", "--cel", "Test 5"]), 5)
            atrapa_sdk.assert_not_called()

    def test_kod_3_nie_przechodzi_na_api(self):
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=3), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-203", "--cel", "Timeout"]), 3)
            atrapa_sdk.assert_not_called()

    def test_blad_api_zwraca_oryginalny_kod_i_sprzata(self):
        # kod 4 + blad sdk_run (kod 6: brak klucza) -> wraca kod 4 i brak osieroconego output/WYKONAWCA_API
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", return_value=(6, "", "brak klucza")):
            kod = zlec.main([self.AGENT_DOK, "ZAD-204", "--cel", "Blad API"])
        self.assertEqual(kod, 4)
        self.assertIsNone(czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-204"))
        self.assertFalse((self.korzen / self.AGENT_DOK / "input" / "ZAD-204" / wykonawcy.ZNACZNIK_API).exists())

    def test_subskrypcja_wylaczona_i_wlaczona_pomijana_bez_bledu(self):
        # 1) subskrypcja wylaczona (domyslnie) -> pominieta, idzie api
        self.ustaw_wykonawcow({
            "kolejnosc": ["antigravity", "subskrypcja", "api"],
            "wlaczone": {"antigravity": True, "subskrypcja": False, "api": True},
        })
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-301", "--cel", "Sub wyl"]), 0)

        # 2) subskrypcja wlaczona w konfiguracji -> brak implementacji = pominieta bez bledu, idzie api
        self.ustaw_wykonawcow({
            "kolejnosc": ["antigravity", "subskrypcja", "api"],
            "wlaczone": {"antigravity": True, "subskrypcja": True, "api": True},
        })
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-302", "--cel", "Sub wl"]), 0)

    def test_kod_7_atrapy_daje_status_czesciowo_i_dopisek_w_raporcie(self):
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run",
                                  side_effect=self.atrapa_sdk_ok(kod=7, koszt=4.85)):
            kod = zlec.main([self.AGENT_DOK, "ZAD-401", "--cel", "Uciete budzetem"])
        self.assertEqual(kod, 0)
        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-401")
        done = json.loads((wynik / "DONE.json").read_text(encoding="utf-8"))
        self.assertEqual(done["status"], "czesciowo")
        raport = (wynik / "RAPORT.md").read_text(encoding="utf-8")
        self.assertIn("kod 7", raport)
        self.assertIn("pliki/analiza.md", raport)

    def test_kod_repo_kopia_robocza_patch_i_bramka_oraz_kod_7(self):
        # pas z repozytorium i bramka: sprawdza zbuduj_kopie, zmiany.patch, czyszczenie kopii i start odbior_auto
        def _auto_od_razu(cmd):
            self.tlo.append(cmd)
            if len(cmd) >= 3 and str(cmd[2]).endswith("odbior_auto.py"):
                wyn = czekaj.znajdz_wynik(self.korzen / self.AGENT_REPO, "ZAD-402")
                if wyn:
                    zapisz(wyn / "AUTO.json", json.dumps(
                        {"bramka": "zielona", "poziom": "A", "galaz": "gemini-ZAD-402"}))

        with mock.patch.object(czekaj.eksport, "uruchom_w_tle", side_effect=_auto_od_razu), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run",
                                  side_effect=self.atrapa_sdk_ok(kod=7, koszt=3.5, modyfikuj_repo=True)):
            kod = zlec.main([self.AGENT_REPO, "ZAD-402", "--cel", "Popraw app.py", "--wykonawca", "api"])
        self.assertEqual(kod, 0)
        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_REPO, "ZAD-402")
        done = json.loads((wynik / "DONE.json").read_text(encoding="utf-8"))
        self.assertEqual(done["status"], "czesciowo")
        self.assertEqual(done["baza"], self.hash1)
        patch = (wynik / "zmiany.patch").read_text(encoding="utf-8")
        self.assertIn("zmienione przez api", patch)
        # kopia robocza przywrocona do stanu czystego
        repo = self.korzen / self.AGENT_REPO / "prace" / "ZAD-402" / "repo"
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")
        self.assertIn("--allow-bash", self.wywolania_sdk[0]["cmd"])
        self.assertTrue(any("odbior_auto.py" in str(c[2]) for c in self.tlo))
        self.assertTrue(any("odbior.py" in str(c[2]) for c in self.tlo))
        raport = (wynik / "RAPORT.md").read_text(encoding="utf-8")
        self.assertIn("zmiany.patch", raport)

    def test_terminal_api_zawsze_albo_tylko_z_repo(self):
        def _auto_od_razu(cmd):
            # bramka pasa z repozytorium: AUTO.json od razu, zeby czekaj nie czekal na odbior_auto
            if len(cmd) >= 3 and str(cmd[2]).endswith("odbior_auto.py"):
                wyn = czekaj.znajdz_wynik(self.korzen / self.AGENT_REPO, "ZAD-524")
                if wyn:
                    zapisz(wyn / "AUTO.json", json.dumps({"bramka": "zielona", "poziom": "A"}))

        with mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()), \
                mock.patch.object(czekaj.eksport, "uruchom_w_tle", side_effect=_auto_od_razu):
            # domyslnie (terminal: zawsze) paczka dokumentowa bez repozytorium tez dostaje --allow-bash
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-521", "--cel", "Testy z materialow",
                                        "--wykonawca", "api"]), 0)
            self.ustaw_wykonawcow({"api": {"terminal": "zawsze"}})
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-522", "--cel", "Jawnie zawsze",
                                        "--wykonawca", "api"]), 0)
            # terminal: repo -> bez repozytorium brak --allow-bash, z repozytorium jest
            self.ustaw_wykonawcow({"api": {"terminal": "repo"}})
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-523", "--cel", "Bez terminala",
                                        "--wykonawca", "api"]), 0)
            self.assertEqual(zlec.main([self.AGENT_REPO, "ZAD-524", "--cel", "Repo z terminalem",
                                        "--wykonawca", "api"]), 0)
        w1, w2, w3, w4 = self.wywolania_sdk
        self.assertIn("--allow-bash", w1["cmd"])
        self.assertIn("--allow-bash", w2["cmd"])
        self.assertNotIn("--allow-bash", w3["cmd"])
        self.assertIn("--allow-bash", w4["cmd"])

    def test_siec_przekazuje_allow_web_i_model_z_zamowienia(self):
        with mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            # 1) z --siec i bez --model -> --allow-web + opus (domyslny)
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-501", "--cel", "Research", "--siec",
                                        "--wykonawca", "api"]), 0)
            # 2) bez --siec i z --model opus-high + --max-usd 12 -> brak --allow-web + opus + max-usd 12
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-502", "--cel", "Trudne", "--model", "opus-high",
                                        "--max-usd", "12", "--wykonawca", "api"]), 0)
            # 3) bez --siec i z --model neon-xhigh -> opus (domyslny, nigdy inne)
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-503", "--cel", "Inny model", "--model", "neon-xhigh",
                                        "--wykonawca", "api"]), 0)

        w1, w2, w3 = self.wywolania_sdk
        self.assertIn("--allow-web", w1["cmd"])
        self.assertEqual(w1["model"], "opus")

        self.assertNotIn("--allow-web", w2["cmd"])
        self.assertEqual(w2["model"], "opus")
        self.assertEqual(_arg(w2["cmd"], "--max-usd"), "12")

        self.assertNotIn("--allow-web", w3["cmd"])
        self.assertEqual(w3["model"], "opus")

    def test_max_turns_trafia_do_sdk_run_i_przycina_wartosci_powyzej_200(self):
        with mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            # 1) domyslnie (brak wykonawcy.json): --max-turns 200 i --max-usd 20
            self.assertEqual(
                zlec.main([self.AGENT_DOK, "ZAD-511", "--cel", "Domyslne limity", "--wykonawca", "api"]), 0
            )
            # 2) wartosc z konfiguracji powyzej 200 jest przycinana do 200
            self.ustaw_wykonawcow({
                "kolejnosc": ["antigravity", "subskrypcja", "api"],
                "wlaczone": {"antigravity": True, "subskrypcja": False, "api": True},
                "api": {"model_domyslny": "sonnet", "max_usd": 20, "max_tur": 350},
            })
            self.assertEqual(
                zlec.main([self.AGENT_DOK, "ZAD-512", "--cel", "Za duzo tur", "--wykonawca", "api"]), 0
            )
            # 3) wartosc ponizej 200 przechodzi bez zmian
            self.ustaw_wykonawcow({
                "kolejnosc": ["antigravity", "subskrypcja", "api"],
                "wlaczone": {"antigravity": True, "subskrypcja": False, "api": True},
                "api": {"model_domyslny": "sonnet", "max_usd": 20, "max_tur": 120},
            })
            self.assertEqual(
                zlec.main([self.AGENT_DOK, "ZAD-513", "--cel", "Mniej tur", "--wykonawca", "api"]), 0
            )

        w1, w2, w3 = self.wywolania_sdk
        self.assertEqual(_arg(w1["cmd"], "--max-turns"), "200")
        self.assertEqual(_arg(w1["cmd"], "--max-usd"), "20")
        self.assertEqual(_arg(w2["cmd"], "--max-turns"), "200")
        self.assertEqual(_arg(w3["cmd"], "--max-turns"), "120")

    def test_opcje_wykonawca_api_i_antigravity_oraz_bledy_opcji(self):
        # --wykonawca api omija Antigravity
        with mock.patch.object(zlec.czekaj, "czekaj") as atrapa_cz, \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            kod = zlec.main([self.AGENT_DOK, "ZAD-601", "--cel", "Pilne API", "--wykonawca", "api"])
        self.assertEqual(kod, 0)
        atrapa_cz.assert_not_called()
        self.assertEqual(len(self.wywolania_sdk), 1)
        self.assertTrue(any("wykonawca: api (opus)" in k for k in self.komunikaty))

        # --wykonawca antigravity NIE przechodzi na API mimo wlaczonego api
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4) as atrapa_cz, \
                mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            kod4 = zlec.main([self.AGENT_DOK, "ZAD-602", "--cel", "Tylko AG 4", "--wykonawca", "antigravity"])
        self.assertEqual(kod4, 4)
        atrapa_cz.assert_called_once()
        atrapa_sdk.assert_not_called()

        with mock.patch.object(zlec.czekaj, "czekaj", return_value=5), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            kod5 = zlec.main([self.AGENT_DOK, "ZAD-603", "--cel", "Tylko AG 5", "--wykonawca", "antigravity"])
        self.assertEqual(kod5, 5)
        atrapa_sdk.assert_not_called()

        # --max-usd > 20 albo <= 0 -> kod 2, brak paczki
        self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-604", "--cel", "Za drogo", "--max-usd", "25"]), 2)
        self.assertFalse((self.korzen / self.AGENT_DOK / "input" / "ZAD-604").exists())
        # --wykonawca api + --bez-czekania -> kod 2
        self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-605", "--cel", "Sprzeczne",
                                    "--wykonawca", "api", "--bez-czekania"]), 2)
        self.assertFalse((self.korzen / self.AGENT_DOK / "input" / "ZAD-605").exists())

    def test_podproces_atrapy_sdk_run_z_create_no_window(self):
        fake_py = self.tmp / "fake_sdk_run.py"
        zapisz(fake_py, FAKE_SDK_SCRIPT)
        with mock.patch.object(wykonawcy, "SDK_RUN_PYTHON", Path(sys.executable)), \
                mock.patch.object(wykonawcy, "SDK_RUN_PY", fake_py):
            kod = zlec.main([self.AGENT_DOK, "ZAD-701", "--cel", "Test podprocesu", "--wykonawca", "api"])
        self.assertEqual(kod, 0)
        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-701")
        self.assertEqual((wynik / "pliki" / "wynik.md").read_text(encoding="utf-8"), "wynik z procesu atrapy\n")
        mj = json.loads((wynik / "MODEL.json").read_text(encoding="utf-8"))
        self.assertEqual(mj["wykonawca"], "api")
        self.assertAlmostEqual(mj["koszt_usd"], 0.1234)
        self.assertEqual(mj["sesja"], "sess-sub-1")


class TestBrakPodwojnegoStartu(RelayTestu):
    """Punkt 4: paczka przejeta przez api nie jest startowana przez relay; api nie rusza aktywnej rozmowy AG."""

    def test_paczka_przejeta_przez_api_nie_jest_startowana_przez_relay(self):
        self.ustaw(rownolegle=2)
        self.paczka("ZAD-1", Typ="dokument")
        self.paczka("ZAD-2", Typ="dokument")

        wynik_dir, przen, odm = wykonawcy.przejmij_paczke_api(self.lane, self.AGENT, "ZAD-1", "sonnet")
        self.assertIsNotNone(wynik_dir)
        self.assertIsNone(odm)
        self.assertTrue((self.lane / "input" / "ZAD-1" / wykonawcy.ZNACZNIK_API).is_file())
        self.assertFalse((self.lane / "relay.lock").exists())

        # Antigravity wraca w trakcie biegu api -> relay bierze TYLKO ZAD-2, nigdy ZAD-1
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertIn("ZAD-2", self.rozmowy[0]["tekst"])
        self.assertNotIn("ZAD-1", self.rozmowy[0]["tekst"])

        # nawet gdyby folder w output zostal usuniety, sam znacznik WYKONAWCA_API nadal chroni przed relayem
        shutil.rmtree(wynik_dir)
        self.assertNotIn("ZAD-1", relay.gotowe(self.lane))

        wykonawcy.zwolnij_przejecie_api(self.lane, self.AGENT, "ZAD-1", wynik_dir, przen, sukces=False)
        self.assertIn("ZAD-1", relay.gotowe(self.lane))

    def test_api_nie_rusza_paczki_ktorej_rozmowa_w_antigravity_juz_trwa(self):
        self.ustaw(rownolegle=2)
        self.paczka("ZAD-10", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        # relay zostawil znacznik ROZMOWA_TRWA i wpis w relay_stan
        self.assertTrue((self.lane / "input" / "ZAD-10" / relay.ZNACZNIK_ANTIGRAVITY).is_file())

        with mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            ok, blad = wykonawcy.wykonaj_api(
                self.AGENT, "ZAD-10", self.pas_relay, self.korzen / "_narzedzia" / "pasy.json",
                powod="kolejka nie odbiera", korzen=self.korzen,
            )
        self.assertFalse(ok)
        self.assertIn("Antigravity", blad)
        atrapa_sdk.assert_not_called()

    def test_api_nie_rusza_paczki_w_toku_bez_done(self):
        self.ustaw()
        self.paczka("ZAD-11", Typ="dokument")
        (self.lane / "output" / "ZAD-11_2026-12-01").mkdir()
        wynik_dir, _przen, odm = wykonawcy.przejmij_paczke_api(self.lane, self.AGENT, "ZAD-11", "sonnet")
        self.assertIsNone(wynik_dir)
        self.assertIn("w toku", odm)


class TestInformacjeILogOrazUzycie(RelayTestu):
    """Punkt 5: model zastepczy w Antigravity, pole wykonawca w MODEL.json/pula.log, uzycie.py."""

    def test_relay_zapisuje_wykonawca_antigravity_w_model_json_i_log(self):
        self.ustaw()
        self.paczka("ZAD-80", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        self.zakoncz("ZAD-80")
        self.assertEqual(self.relay(), 0)
        wynik = next((self.lane / "output").glob("ZAD-80_*"))
        mj = json.loads((wynik / "MODEL.json").read_text(encoding="utf-8"))
        self.assertEqual(mj["wykonawca"], "antigravity")
        pula_log = (self.korzen / "_logi" / f"pula_{self.AGENT}.log").read_text(encoding="utf-8").splitlines()
        wpis = json.loads(pula_log[-1])
        self.assertEqual(wpis["wykonawca"], "antigravity")

    def test_czekaj_wykrywa_model_zastepczy_bez_pola_model_w_paczce(self):
        self.ustaw()
        self.cfg["model_domyslny"] = {"kod": "sonnet", "recenzja": "sonnet", "dokument": "sonnet"}
        pasy_plik = self.korzen / "_narzedzia" / "pasy.json"
        zapisz(pasy_plik, json.dumps(self.cfg))

        # PACZKA.md BEZ pola Model -> domyslny to sonnet (claude), a poszlo na gemini-4-neon-high
        self.paczka("ZAD-81", Typ="dokument")
        folder = self.lane / "output" / "ZAD-81_2026-12-01"
        folder.mkdir(parents=True)
        zapisz(folder / "DONE.json", json.dumps({"id": "ZAD-81", "status": "ok", "podsumowanie": "ok",
                                                 "model": "gemini-4-neon-high"}))
        zapisz(folder / "MODEL.json", json.dumps({
            "wykonawca": "antigravity",
            "zamowiony": "gemini-4-neon-high",
            "uzyte": {"Gemini 4 Neon (High)": 5},
        }))

        komunikaty = []
        with mock.patch.object(czekaj, "KORZEN", self.korzen), \
                mock.patch.object(czekaj, "PASY", pasy_plik), \
                mock.patch.object(czekaj.eksport, "uruchom_w_tle", lambda _c: None), \
                mock.patch.object(czekaj.eksport, "wypisz", komunikaty.append):
            kod = czekaj.czekaj(self.AGENT, "ZAD-81", timeout_min=1)
        self.assertEqual(kod, 0)
        self.assertTrue(any("wykonawca: antigravity (Gemini 4 Neon (High), model zastepczy)" == k
                            for k in komunikaty), komunikaty)
        self.assertTrue(any("puli zastepczej (gemini-4-neon-high)" in k for k in komunikaty), komunikaty)

    def test_uzycie_pokazuje_liczbe_paczek_na_wykonawce(self):
        self.ustaw()
        teraz = datetime(2026, 12, 1, 20, 0, 0)
        wpisy = [
            # stary wpis bez pola wykonawca -> liczony jako antigravity (2 paczki)
            {"czas": "2026-11-30T10:00:00", "paczki": ["ZAD-1", "ZAD-2"], "wywolania": 10,
             "uzyte": {"Gemini 4 Neon (High)": 10}},
            # nowy wpis antigravity (1 paczka)
            {"czas": "2026-12-01T12:00:00", "wykonawca": "antigravity", "paczki": ["ZAD-3"], "wywolania": 5,
             "uzyte": {"Claude Sonnet 5.5 (High)": 5}},
            # wpis api (1 paczka, z kosztem USD)
            {"czas": "2026-12-01T15:00:00", "wykonawca": "api", "paczki": ["ZAD-4"], "wywolania": 4,
             "model": "sonnet", "koszt_usd": 0.75, "uzyte": {"claude-sonnet": 4}},
        ]
        zapisz(
            self.korzen / "_logi" / f"pula_{self.AGENT}.log",
            "\n".join(json.dumps(w) for w in wpisy) + "\n",
        )
        raport = uzycie.podsumuj(self.korzen, teraz=teraz)
        self.assertIn("| Wykonawcy |", raport)
        self.assertIn("antigravity: 3, api: 1", raport)
        self.assertIn("Paczki na wykonawcę: antigravity: 3, api: 1 (koszt API: 0.7500 USD)", raport)


if __name__ == "__main__":
    unittest.main()
