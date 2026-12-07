"""Testy jednostkowe wykonawcy subskrypcja (claude -p) i przelacznika.

Zero prawdziwych wywolan Claude CLI ani API: proces claude oraz sdk_run sa zastapione atrapami.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pas import BazaTestu, git, szablon_paczki, zapisz  # noqa: E402
import czekaj  # noqa: E402
import przelacznik  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import uzycie  # noqa: E402
import ustawienia  # noqa: E402
import wykonawcy  # noqa: E402
import zlec  # noqa: E402


FAKE_CLAUDE_PY = '''\
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({
        "loggedIn": True,
        "authMethod": "claude.ai",
        "email": "uzytkownik-a@example.test",
        "configDirectory": os.environ.get("CLAUDE_CONFIG_DIR"),
    }))
    sys.exit(0)

prompt = sys.stdin.read()
cwd = Path.cwd()
(cwd / "pliki").mkdir(parents=True, exist_ok=True)
(cwd / "pliki" / "raport_sub.md").write_text("wynik z podprocesu claude\\n", encoding="utf-8")
(cwd / "pliki" / "env_dump.json").write_text(json.dumps({
    "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR"),
    "ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY"),
    "ANTHROPIC_AUTH_TOKEN": os.environ.get("ANTHROPIC_AUTH_TOKEN"),
    "CLAUDE_CODE_USE_BEDROCK": os.environ.get("CLAUDE_CODE_USE_BEDROCK"),
    "CLAUDE_CODE_USE_VERTEX": os.environ.get("CLAUDE_CODE_USE_VERTEX"),
    "CLAUDE_CODE_USE_FOUNDRY": os.environ.get("CLAUDE_CODE_USE_FOUNDRY"),
    "prompt_len": len(prompt),
    "args": args,
}), encoding="utf-8")
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Zakonczono w podprocesie atrapy claude.",
    "num_turns": 4,
    "total_cost_usd": 0.4567,
    "session_id": "cli-sess-1",
    "usage": {
        "input_tokens": 1200,
        "output_tokens": 350,
        "cache_read_input_tokens": 500,
        "cache_creation_input_tokens": 100,
    },
    "modelUsage": {
        "claude-opus-4-6": {"inputTokens": 1200, "outputTokens": 350}
    },
}))
'''


def _arg(cmd, nazwa):
    return cmd[cmd.index(nazwa) + 1] if nazwa in cmd else None


class TestSubskrypcjaKonfiguracjaIModel(unittest.TestCase):
    """Konfiguracja subskrypcji, wybor modelu, czyszczenie srodowiska i wykrywanie limitu."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sub_cfg_"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_wykonawcy_json_ma_sekcje_subskrypcja(self):
        # struktura sekcji, nie biezacy stan: konto i wlaczone.subskrypcja ustawia przelacznik.py
        sub_plik = json.loads((KOD / "wykonawcy.example.json").read_text(encoding="utf-8-sig"))["subskrypcja"]
        self.assertIn("konto", sub_plik)
        self.assertTrue(sub_plik["konto"] is None or isinstance(sub_plik["konto"], str))
        self.assertIsInstance(sub_plik["konta"], dict)
        self.assertTrue(sub_plik["konta"])
        for nazwa, konto in sub_plik["konta"].items():
            self.assertIsInstance(konto["config_dir"], str, nazwa)
            self.assertTrue(konto["config_dir"].strip(), nazwa)
        self.assertIn(sub_plik["model_domyslny"], wykonawcy.SUB_DOZWOLONE_MODELE)
        self.assertIsInstance(sub_plik["max_tur"], int)
        self.assertGreater(sub_plik["max_tur"], 0)
        self.assertIsInstance(sub_plik["timeout_min"], (int, float))
        self.assertGreater(sub_plik["timeout_min"], 0)
        self.assertIn(sub_plik["terminal"], wykonawcy.TERMINAL_TRYBY)

        cfg = wykonawcy.wczytaj_konfiguracje(sciezka=KOD / "wykonawcy.example.json")
        sub = cfg["subskrypcja"]
        for klucz in wykonawcy.DOMYSLNA_KONFIGURACJA["subskrypcja"]:     # wczytanie bez cichego powrotu do domyslnych
            self.assertEqual(sub[klucz], sub_plik[klucz], klucz)
        if sub["konto"] is not None:
            self.assertIn(sub["konto"], sub["konta"])         # przelacznik zapisuje tylko znane konto
        if cfg["wlaczone"]["subskrypcja"] and sub["konto"]:
            self.assertEqual(wykonawcy.aktywne_konto_subskrypcji(cfg),
                             (sub["konto"], sub["konta"][sub["konto"]]["config_dir"]))
        else:
            self.assertEqual(wykonawcy.aktywne_konto_subskrypcji(cfg), (None, None))

    def test_domyslna_sekcja_subskrypcja(self):
        sub = wykonawcy.DOMYSLNA_KONFIGURACJA["subskrypcja"]
        self.assertIsNone(sub["konto"])
        self.assertEqual(sub["konta"]["A"]["config_dir"], ustawienia.KONTA_SUBSKRYPCJI["A"])
        self.assertEqual(sub["konta"]["B"]["config_dir"], ustawienia.KONTA_SUBSKRYPCJI["B"])
        self.assertEqual(sub["model_domyslny"], "opus")
        self.assertEqual(sub["max_tur"], 80)
        self.assertEqual(sub["timeout_min"], 90)
        self.assertEqual(sub["terminal"], "zawsze")
        self.assertIs(wykonawcy.DOMYSLNA_KONFIGURACJA["wlaczone"]["subskrypcja"], False)
        self.assertEqual(wykonawcy.aktywne_konto_subskrypcji(wykonawcy.DOMYSLNA_KONFIGURACJA), (None, None))

    def test_wybor_modelu_opus_domyslnie_sonnet_na_zamowienie_nigdy_inny(self):
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("# P\n- **Typ:** dokument\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** neon-high\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** fable\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** opus[1m]\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** haiku\n"), "opus")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** sonnet\n"), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** sonnet-high\n"), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** claude-sonnet-5-5-max\n"), "sonnet")
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji("- **Model:** sonnet[1m]\n"), "sonnet")
        # komentarz w szablonie nie zamawia modelu
        szablon = szablon_paczki()
        self.assertEqual(wykonawcy.wybierz_model_subskrypcji(szablon), "opus")

    def test_srodowisko_usuwa_zmienne_api_i_ustawia_config_dir(self):
        baza = {
            "PATH": "C:/Windows/System32",
            "ANTHROPIC_API_KEY": "sk-ant-tajny",
            "ANTHROPIC_AUTH_TOKEN": "tok-tajny",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CODE_USE_VERTEX": "1",
            "CLAUDE_CODE_USE_FOUNDRY": "1",
            "CLAUDE_CONFIG_DIR": "C:/stary",
            "ZACHOWAJ": "ok",
        }
        env = wykonawcy.srodowisko_subskrypcji("C:/Users/uzytkownik/.claude-a", baza_env=baza)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], "C:/Users/uzytkownik/.claude-a")
        self.assertEqual(env["ZACHOWAJ"], "ok")
        for zakazana in wykonawcy.ZMIENNE_KLUCZA_API:
            self.assertNotIn(zakazana, env)

    def test_komenda_claude_opcje_i_narzedzia(self):
        cmd_dok = wykonawcy.zbuduj_komende_claude(
            "claude.cmd", "opus", {"repo": False, "siec": False}, add_dirs=["C:/in/T1"]
        )
        self.assertIn("-p", cmd_dok)
        self.assertEqual(_arg(cmd_dok, "--model"), "opus")
        self.assertIn("--safe-mode", cmd_dok)
        self.assertNotIn("--bare", cmd_dok)
        self.assertNotIn("--max-turns", cmd_dok)
        self.assertEqual(_arg(cmd_dok, "--permission-mode"), "dontAsk")
        self.assertEqual(_arg(cmd_dok, "--permission-prompts"), "none")
        self.assertEqual(_arg(cmd_dok, "--output-format"), "json")
        self.assertIn("--no-session-persistence", cmd_dok)
        self.assertEqual(_arg(cmd_dok, "--tools"), "Read,Edit,Write,Glob,Grep")
        self.assertEqual(_arg(cmd_dok, "--allowedTools"), "Read,Edit,Write,Glob,Grep")
        self.assertEqual(_arg(cmd_dok, "--add-dir"), "C:/in/T1")

        cmd_repo = wykonawcy.zbuduj_komende_claude("claude.cmd", "sonnet", {"repo": True, "siec": False})
        self.assertEqual(_arg(cmd_repo, "--tools"), "Read,Edit,Write,Glob,Grep,Bash")
        self.assertNotIn("WebSearch", _arg(cmd_repo, "--tools"))

        cmd_siec = wykonawcy.zbuduj_komende_claude("claude.cmd", "opus", {"repo": False, "siec": True})
        self.assertEqual(_arg(cmd_siec, "--tools"), "Read,Edit,Write,Glob,Grep,WebSearch,WebFetch")
        self.assertNotIn("Bash", _arg(cmd_siec, "--tools"))

    def test_komenda_claude_terminal_zawsze_albo_repo(self):
        dok = {"repo": False, "siec": False}
        cmd_zawsze = wykonawcy.zbuduj_komende_claude("claude.cmd", "opus", dok, terminal="zawsze")
        self.assertEqual(_arg(cmd_zawsze, "--tools"), "Read,Edit,Write,Glob,Grep,Bash")
        self.assertEqual(_arg(cmd_zawsze, "--allowedTools"), "Read,Edit,Write,Glob,Grep,Bash")
        cmd_siec = wykonawcy.zbuduj_komende_claude("claude.cmd", "opus", {"repo": False, "siec": True},
                                                   terminal="zawsze")
        self.assertEqual(_arg(cmd_siec, "--tools"), "Read,Edit,Write,Glob,Grep,Bash,WebSearch,WebFetch")
        cmd_repo_tryb = wykonawcy.zbuduj_komende_claude("claude.cmd", "opus", dok, terminal="repo")
        self.assertEqual(_arg(cmd_repo_tryb, "--tools"), "Read,Edit,Write,Glob,Grep")
        cmd_repo = wykonawcy.zbuduj_komende_claude("claude.cmd", "opus", {"repo": True}, terminal="repo")
        self.assertEqual(_arg(cmd_repo, "--tools"), "Read,Edit,Write,Glob,Grep,Bash")

    def test_wykrycie_limitu_z_resetem_i_bez_resetu(self):
        teraz = datetime(2026, 12, 1, 12, 0, 0).timestamp()
        cli_ok = wykonawcy._parsuj_wynik_claude(
            json.dumps({
                "is_error": True,
                "result": "You've hit your weekly limit. Resets in 2h30m.",
                "num_turns": 0,
            }),
            "opus",
        )
        lim = wykonawcy.wykryj_limit_subskrypcji(1, cli_ok, teraz=teraz)
        self.assertIsNotNone(lim)
        self.assertEqual(lim["reset"], "2026-12-01T14:30:00")
        self.assertEqual(lim["do"], "2026-12-01T14:30:00")

        cli_bez_czasu = wykonawcy._parsuj_wynik_claude(
            json.dumps({"is_error": True, "errors": ["credits_required"]}),
            "opus",
        )
        lim2 = wykonawcy.wykryj_limit_subskrypcji(1, cli_bez_czasu, teraz=teraz)
        self.assertIsNotNone(lim2)
        self.assertIsNone(lim2["reset"])
        self.assertEqual(lim2["do"], "2026-12-01T13:00:00")

        # zwykly sukces wspominajacy o limicie w tresci NIE jest limitem
        cli_sukces = wykonawcy._parsuj_wynik_claude(
            json.dumps({
                "is_error": False,
                "subtype": "success",
                "num_turns": 3,
                "result": "Raport opisuje wzorzec You've hit your weekly limit.",
            }),
            "opus",
        )
        self.assertIsNone(wykonawcy.wykryj_limit_subskrypcji(0, cli_sukces, teraz=teraz))


class TestSubskrypcjaWykonanie(BazaTestu):
    """Przebiegi zlec.py z atrapa claude i atrapa sdk_run: pominiecie, sukces, auth, limit, repo, uzycie."""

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

        self.konto_a_dir = str(self.tmp / "claude_konto_a")
        self.konto_b_dir = str(self.tmp / "claude_konto_b")
        self.tlo = []
        self.komunikaty = []
        self.wywolania_sdk = []
        self.wywolania_claude = []

        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen),
            (czekaj, "PASY", self.cfg_plik),
            (czekaj, "CO_ILE_S", 0),
            (wykonawcy, "KORZEN", self.korzen),
            (wykonawcy, "WYKONAWCY_PLIK", None),
            (przelacznik, "KORZEN", self.korzen),
            (przelacznik, "WYKONAWCY_PLIK", None),
            (relay, "KORZEN", self.korzen),
            (czekaj.eksport, "uruchom_w_tle", self.tlo.append),
            (zlec.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def ustaw_wykonawcow(self, sub_wlaczona=False, konto=None, api_wlaczone=True, sub_terminal=None):
        dane = {
            "kolejnosc": ["antigravity", "subskrypcja", "api"],
            "wlaczone": {
                "antigravity": True,
                "subskrypcja": sub_wlaczona,
                "api": api_wlaczone,
            },
            "subskrypcja": {
                "konto": konto,
                "konta": {
                    "A": {"config_dir": self.konto_a_dir},
                    "B": {"config_dir": self.konto_b_dir},
                },
                "model_domyslny": "opus",
                "max_tur": 80,
                "timeout_min": 90,
            },
            "api": {"model_domyslny": "sonnet", "max_usd": 5},
        }
        if sub_terminal is not None:
            dane["subskrypcja"]["terminal"] = sub_terminal
        zapisz(self.korzen / "_narzedzia" / "wykonawcy.json", json.dumps(dane))

    def atrapa_sdk_ok(self):
        def _run(cmd, timeout_s=None):
            cwd = Path(_arg(cmd, "--cwd"))
            out_plik = Path(_arg(cmd, "-o"))
            model = _arg(cmd, "-m")
            self.wywolania_sdk.append({"cmd": list(cmd), "cwd": cwd, "model": model})
            zapisz(cwd / "pliki" / "z_api.md", "# Z API\n")
            out_plik.write_text("Zrobiono przez API.", encoding="utf-8")
            stdout = json.dumps({
                "out": str(out_plik),
                "status": "ok",
                "model": f"claude-{model}-api",
                "num_turns": 2,
                "cost_usd": 0.25,
                "session_id": "api-1",
            })
            return 0, stdout, ""
        return _run

    def atrapa_claude(
        self,
        auth_ok=True,
        auth_method="claude.ai",
        kod=0,
        is_error=False,
        result="Wykonano przez atrape claude.",
        errors=None,
        stderr="",
        modyfikuj_repo=False,
        zapisz_pliki=True,
        zapisz_czesciowe_przed_bledem=False,
    ):
        def _run(cmd, cwd=None, env=None, stdin_tekst=None, timeout_s=None):
            self.wywolania_claude.append({
                "cmd": list(cmd),
                "cwd": cwd,
                "env": dict(env or {}),
                "stdin": stdin_tekst,
                "timeout_s": timeout_s,
            })
            if len(cmd) >= 3 and cmd[1] == "auth" and cmd[2] == "status":
                if not auth_ok:
                    return 1, json.dumps({"loggedIn": False, "authMethod": auth_method}), "not logged in"
                return 0, json.dumps({
                    "loggedIn": True,
                    "authMethod": auth_method,
                    "email": "uzytkownik@example.test",
                }), ""

            model = _arg(cmd, "--model") or "opus"
            if cwd is not None and (zapisz_czesciowe_przed_bledem or (kod == 0 and not is_error and zapisz_pliki)):
                cwd_p = Path(cwd)
                if modyfikuj_repo:
                    zapisz(cwd_p / "src" / "app.py", "print('zmienione przez subskrypcje')\n")
                else:
                    zapisz(cwd_p / "pliki" / "wynik_sub.md", "# Wynik subskrypcji\n")
            odp = {
                "type": "result",
                "subtype": "error" if (kod != 0 or is_error) else "success",
                "is_error": is_error,
                "result": result,
                "errors": errors or [],
                "num_turns": 5 if kod == 0 and not is_error else 0,
                "total_cost_usd": 0.91,
                "session_id": "sub-sess-42",
                "usage": {
                    "input_tokens": 2000,
                    "output_tokens": 400,
                    "cache_read_input_tokens": 1000,
                    "cache_creation_input_tokens": 200,
                },
                "modelUsage": {f"claude-{model}-sub": {"inputTokens": 2000, "outputTokens": 400}},
            }
            return kod, json.dumps(odp), stderr
        return _run

    def test_wylaczona_albo_bez_konta_pominieta_idzie_na_api(self):
        # 1) subskrypcja wylaczona
        self.ustaw_wykonawcow(sub_wlaczona=False, konto="A")
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude") as atrapa_cl, \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-101", "--cel", "Sub wyl"]), 0)
            atrapa_cl.assert_not_called()

        # 2) subskrypcja wlaczona, ale konto=None
        self.ustaw_wykonawcow(sub_wlaczona=True, konto=None)
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude") as atrapa_cl, \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-102", "--cel", "Bez konta"]), 0)
            atrapa_cl.assert_not_called()

        # 3) subskrypcja wlaczona, ale nieistniejace konto "Z"
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="Z")
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude") as atrapa_cl, \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-103", "--cel", "Zle konto"]), 0)
            atrapa_cl.assert_not_called()

        self.assertEqual(len(self.wywolania_sdk), 3)

    def test_wlaczona_konto_a_wykonuje_paczke_i_wypisuje_wykonawce(self):
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="A")
        brudne_env = {
            "ANTHROPIC_API_KEY": "sk-ant-nie-uzywac",
            "ANTHROPIC_AUTH_TOKEN": "tok-nie-uzywac",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CODE_USE_VERTEX": "1",
            "CLAUDE_CODE_USE_FOUNDRY": "1",
        }
        with mock.patch.dict(os.environ, brudne_env, clear=False), \
                mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude", side_effect=self.atrapa_claude()), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
            kod = zlec.main([self.AGENT_DOK, "ZAD-201", "--cel", "Analiza przez subskrypcje"])
            atrapa_sdk.assert_not_called()

        self.assertEqual(kod, 0)
        # wywolanie 0 = auth status, wywolanie 1 = claude -p
        self.assertEqual(len(self.wywolania_claude), 2)
        auth_call, run_call = self.wywolania_claude
        for wyw in (auth_call, run_call):
            self.assertEqual(wyw["env"].get("CLAUDE_CONFIG_DIR"), self.konto_a_dir)
            for zakazana in wykonawcy.ZMIENNE_KLUCZA_API:
                self.assertNotIn(zakazana, wyw["env"])
        self.assertEqual(_arg(run_call["cmd"], "--model"), "opus")
        self.assertIn("=== INSTRUKCJA.md ===", run_call["stdin"])
        self.assertIn("=== PACZKA.md ===", run_call["stdin"])
        self.assertIn("Analiza przez subskrypcje", run_call["stdin"])
        self.assertEqual(run_call["timeout_s"], 90 * 60.0)

        wynik = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-201")
        self.assertIsNotNone(wynik)
        self.assertTrue((wynik / "pliki" / "wynik_sub.md").is_file())
        self.assertTrue((wynik / "RAPORT.md").is_file())
        self.assertTrue((wynik / "POWIADOMIONY").is_file())
        done = json.loads((wynik / "DONE.json").read_text(encoding="utf-8"))
        self.assertEqual((done["id"], done["status"]), ("ZAD-201", "ok"))

        mj = json.loads((wynik / "MODEL.json").read_text(encoding="utf-8"))
        self.assertEqual(mj["wykonawca"], "subskrypcja")
        self.assertEqual(mj["konto"], "A")
        self.assertEqual(mj["zamowiony"], "opus")
        self.assertEqual(mj["tokeny"]["input"], 2000)
        self.assertEqual(mj["tokeny"]["output"], 400)
        self.assertAlmostEqual(mj["koszt_nominalny_usd"], 0.91)
        self.assertNotIn("koszt_usd", mj)

        pula_linie = (self.korzen / "_logi" / f"pula_{self.AGENT_DOK}.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(pula_linie), 1)
        wpis = json.loads(pula_linie[0])
        self.assertEqual(wpis["wykonawca"], "subskrypcja")
        self.assertEqual(wpis["konto"], "A")
        self.assertEqual(wpis["model"], "opus")
        self.assertEqual(wpis["tokeny"]["input"], 2000)

        self.assertTrue(
            any("wykonawca: subskrypcja A (opus), powod: kolejka nie odbiera" in k for k in self.komunikaty),
            self.komunikaty,
        )
        self.assertFalse((self.korzen / self.AGENT_DOK / "input" / "ZAD-201" / wykonawcy.ZNACZNIK_API).exists())

    def test_terminal_subskrypcji_dla_paczki_bez_repo_zawsze_albo_repo(self):
        przypadki = (("ZAD-211", None, True), ("ZAD-212", "zawsze", True), ("ZAD-213", "repo", False))
        for id_, terminal, ma_bash in przypadki:
            self.ustaw_wykonawcow(sub_wlaczona=True, konto="A", sub_terminal=terminal)
            self.wywolania_claude.clear()
            with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                    mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                    mock.patch.object(wykonawcy, "uruchom_claude", side_effect=self.atrapa_claude()), \
                    mock.patch.object(wykonawcy, "uruchom_sdk_run") as atrapa_sdk:
                self.assertEqual(zlec.main([self.AGENT_DOK, id_, "--cel", "Testy z materialow"]), 0)
                atrapa_sdk.assert_not_called()
            narzedzia = _arg(self.wywolania_claude[-1]["cmd"], "--tools").split(",")
            self.assertEqual("Bash" in narzedzia, ma_bash, (terminal, narzedzia))

    def test_brak_logowania_pomija_i_przechodzi_na_api(self):
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="A")
        # przypadek 1: auth status zwraca blad / brak logowania
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude",
                                  side_effect=self.atrapa_claude(auth_ok=False, auth_method="none")), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            kod = zlec.main([self.AGENT_DOK, "ZAD-301", "--cel", "Brak auth"])
        self.assertEqual(kod, 0)
        self.assertEqual(len(self.wywolania_claude), 1)  # tylko auth status, bez claude -p
        self.assertEqual(len(self.wywolania_sdk), 1)
        log_txt = (self.korzen / "_logi" / f"relay_{self.AGENT_DOK}.log").read_text(encoding="utf-8")
        self.assertIn("subskrypcja A: brak logowania", log_txt)
        # brak blokady limitu w pule.json
        self.assertIsNone(wykonawcy.blokada_subskrypcji("A", korzen=self.korzen))

        # przypadek 2: authMethod = api_key (nie subskrypcyjna!) -> tez pomija
        self.wywolania_claude.clear()
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude",
                                  side_effect=self.atrapa_claude(auth_ok=True, auth_method="api_key")), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            kod2 = zlec.main([self.AGENT_DOK, "ZAD-302", "--cel", "Klucz zamiast OAuth"])
        self.assertEqual(kod2, 0)
        self.assertEqual(len(self.wywolania_claude), 1)
        self.assertEqual(len(self.wywolania_sdk), 2)

    def test_limit_subskrypcji_blokuje_w_pule_json_przechodzi_na_api_i_omija_kolejna(self):
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="A")
        # paczka 1: claude zwraca limit (i zostawia czesciowe pliki), wiec blokada + czyszczenie + przejscie na api
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=5), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(
                    wykonawcy, "uruchom_claude",
                    side_effect=self.atrapa_claude(
                        kod=1,
                        is_error=True,
                        result="You've hit your Opus limit. Resets in 2h.",
                        zapisz_czesciowe_przed_bledem=True,
                    ),
                ), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            kod1 = zlec.main([self.AGENT_DOK, "ZAD-401", "--cel", "Trafi limit"])
        self.assertEqual(kod1, 0)
        self.assertEqual(len(self.wywolania_sdk), 1)

        # wynik pochodzi z api, a czesciowy plik z subskrypcji zostal wyczyszczony
        wyn1 = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-401")
        self.assertTrue((wyn1 / "pliki" / "z_api.md").is_file())
        self.assertFalse((wyn1 / "pliki" / "wynik_sub.md").exists())
        mj1 = json.loads((wyn1 / "MODEL.json").read_text(encoding="utf-8"))
        self.assertEqual(mj1["wykonawca"], "api")

        # blokada zapisana w _logi/pule.json pod kluczem subskrypcja_A
        pule = json.loads((self.korzen / "_logi" / "pule.json").read_text(encoding="utf-8"))
        self.assertIn("subskrypcja_A", pule)
        self.assertEqual(pule["subskrypcja_A"]["konto"], "A")
        self.assertIsNotNone(pule["subskrypcja_A"]["do"])
        self.assertIsNotNone(wykonawcy.blokada_subskrypcji("A", korzen=self.korzen))

        # paczka 2: zablokowane konto A jest pomijane BEZ wywolywania claude; od razu idzie api
        self.wywolania_claude.clear()
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=5), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude", side_effect=self.atrapa_claude()), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            kod2 = zlec.main([self.AGENT_DOK, "ZAD-402", "--cel", "Po blokadzie"])
        self.assertEqual(kod2, 0)
        self.assertEqual(self.wywolania_claude, [])
        self.assertEqual(len(self.wywolania_sdk), 2)

    def test_inny_blad_cli_przechodzi_na_api_bez_blokady_i_czysci_repo(self):
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="A")

        def _auto_od_razu(cmd):
            self.tlo.append(cmd)
            if len(cmd) >= 3 and str(cmd[2]).endswith("odbior_auto.py"):
                wyn = czekaj.znajdz_wynik(self.korzen / self.AGENT_REPO, "ZAD-450")
                if wyn:
                    zapisz(wyn / "AUTO.json", json.dumps({"bramka": "zielona", "poziom": "A", "galaz": "g"}))

        with mock.patch.object(czekaj.eksport, "uruchom_w_tle", side_effect=_auto_od_razu), \
                mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(
                    wykonawcy, "uruchom_claude",
                    side_effect=self.atrapa_claude(
                        kod=1,
                        is_error=True,
                        result="Internal connection error",
                        modyfikuj_repo=True,
                        zapisz_czesciowe_przed_bledem=True,
                    ),
                ), \
                mock.patch.object(wykonawcy, "uruchom_sdk_run", side_effect=self.atrapa_sdk_ok()):
            kod = zlec.main([self.AGENT_REPO, "ZAD-450", "--cel", "Awaria CLI"])
        self.assertEqual(kod, 0)
        self.assertEqual(len(self.wywolania_sdk), 1)
        self.assertIsNone(wykonawcy.blokada_subskrypcji("A", korzen=self.korzen))
        # kopia robocza czysta po nieudanej probie subskrypcji i przebiegu api
        repo = self.korzen / self.AGENT_REPO / "prace" / "ZAD-450" / "repo"
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")

    def test_model_opus_domyslnie_i_sonnet_na_zamowienie_w_zlec(self):
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="A")
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude", side_effect=self.atrapa_claude()):
            self.assertEqual(zlec.main([self.AGENT_DOK, "ZAD-501", "--cel", "Domyslny"]), 0)
            self.assertEqual(
                zlec.main([self.AGENT_DOK, "ZAD-502", "--cel", "Sonnet", "--model", "sonnet-high"]), 0
            )
            self.assertEqual(
                zlec.main([self.AGENT_DOK, "ZAD-503", "--cel", "Fable zakazany", "--model", "fable"]), 0
            )
        run_calls = [w for w in self.wywolania_claude if "-p" in w["cmd"]]
        self.assertEqual([_arg(w["cmd"], "--model") for w in run_calls], ["opus", "sonnet", "opus"])

    def test_repo_patch_i_bramka_oraz_prawdziwy_podproces_atrapy_claude(self):
        # 1) repo + patch + bramka przez subskrypcje
        self.ustaw_wykonawcow(sub_wlaczona=True, konto="B")

        def _auto_od_razu(cmd):
            self.tlo.append(cmd)
            if len(cmd) >= 3 and str(cmd[2]).endswith("odbior_auto.py"):
                wyn = czekaj.znajdz_wynik(self.korzen / self.AGENT_REPO, "ZAD-601")
                if wyn:
                    zapisz(wyn / "AUTO.json", json.dumps(
                        {"bramka": "zielona", "poziom": "A", "galaz": "gemini-ZAD-601"}))

        with mock.patch.object(czekaj.eksport, "uruchom_w_tle", side_effect=_auto_od_razu), \
                mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value="claude.cmd"), \
                mock.patch.object(wykonawcy, "uruchom_claude",
                                  side_effect=self.atrapa_claude(modyfikuj_repo=True)):
            kod = zlec.main([self.AGENT_REPO, "ZAD-601", "--cel", "Zmien app.py"])
        self.assertEqual(kod, 0)
        wyn = czekaj.znajdz_wynik(self.korzen / self.AGENT_REPO, "ZAD-601")
        patch = (wyn / "zmiany.patch").read_text(encoding="utf-8")
        self.assertIn("zmienione przez subskrypcje", patch)
        repo_dir = self.korzen / self.AGENT_REPO / "prace" / "ZAD-601" / "repo"
        self.assertEqual(git("status", "--porcelain", cwd=repo_dir), "")
        run_call = [w for w in self.wywolania_claude if "-p" in w["cmd"]][0]
        self.assertIn("Bash", _arg(run_call["cmd"], "--tools"))

        # 2) prawdziwy podproces atrapy claude (.cmd na Windows, .sh na POSIX) ze sprawdzeniem srodowiska
        fake_py = self.tmp / "fake_claude.py"
        zapisz(fake_py, FAKE_CLAUDE_PY)
        if os.name == "nt":
            fake_exe = self.tmp / "claude.cmd"
            zapisz(fake_exe, f'@echo off\r\n"{sys.executable}" -I "{fake_py}" %*\r\n')
        else:
            fake_exe = self.tmp / "claude"
            zapisz(fake_exe, f'#!/bin/sh\nexec "{sys.executable}" -I "{fake_py}" "$@"\n')
            os.chmod(fake_exe, 0o755)

        self.ustaw_wykonawcow(sub_wlaczona=True, konto="A")
        brudne_env = {
            "ANTHROPIC_API_KEY": "sk-ant-wyciek",
            "ANTHROPIC_AUTH_TOKEN": "tok-wyciek",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CODE_USE_VERTEX": "1",
            "CLAUDE_CODE_USE_FOUNDRY": "1",
        }
        with mock.patch.dict(os.environ, brudne_env, clear=False), \
                mock.patch.object(zlec.czekaj, "czekaj", return_value=4), \
                mock.patch.object(wykonawcy, "znajdz_claude", return_value=str(fake_exe)):
            kod2 = zlec.main([self.AGENT_DOK, "ZAD-602", "--cel", "Test podprocesu claude"])
        self.assertEqual(kod2, 0)
        wyn2 = czekaj.znajdz_wynik(self.korzen / self.AGENT_DOK, "ZAD-602")
        dump = json.loads((wyn2 / "pliki" / "env_dump.json").read_text(encoding="utf-8"))
        self.assertEqual(dump["CLAUDE_CONFIG_DIR"], self.konto_a_dir)
        for zakazana in wykonawcy.ZMIENNE_KLUCZA_API:
            self.assertIsNone(dump[zakazana])
        self.assertGreater(dump["prompt_len"], 50)
        self.assertIn("-p", dump["args"])

    def test_uzycie_liczy_subskrypcje_osobno_dla_kont(self):
        teraz = datetime(2026, 12, 1, 21, 0, 0)
        wpisy = [
            {"czas": "2026-12-01T10:00:00", "wykonawca": "antigravity", "paczki": ["ZAD-1"], "wywolania": 5,
             "uzyte": {"Gemini 4 Neon (High)": 5}},
            {"czas": "2026-12-01T11:00:00", "wykonawca": "subskrypcja", "konto": "A", "paczki": ["ZAD-2"],
             "wywolania": 4, "model": "opus", "koszt_nominalny_usd": 1.25, "uzyte": {"claude-opus": 4}},
            {"czas": "2026-12-01T12:00:00", "wykonawca": "subskrypcja", "konto": "A", "paczki": ["ZAD-3"],
             "wywolania": 3, "model": "opus", "koszt_nominalny_usd": 0.85, "uzyte": {"claude-opus": 3}},
            {"czas": "2026-12-01T13:00:00", "wykonawca": "subskrypcja", "konto": "B", "paczki": ["ZAD-4"],
             "wywolania": 2, "model": "sonnet", "koszt_nominalny_usd": 0.40, "uzyte": {"claude-sonnet": 2}},
            {"czas": "2026-12-01T14:00:00", "wykonawca": "api", "paczki": ["ZAD-5"], "wywolania": 2,
             "model": "sonnet", "koszt_usd": 0.50, "uzyte": {"claude-sonnet": 2}},
        ]
        zapisz(
            self.korzen / "_logi" / f"pula_{self.AGENT_DOK}.log",
            "\n".join(json.dumps(w) for w in wpisy) + "\n",
        )
        raport = uzycie.podsumuj(self.korzen, teraz=teraz)
        self.assertIn("subskrypcja A: 2", raport)
        self.assertIn("subskrypcja B: 1", raport)
        # koszt nominalny subskrypcji nie trafia do kosztu API
        self.assertIn("(koszt API: 0.5000 USD)", raport)


class TestPrzelacznik(unittest.TestCase):
    """Testy CLI przelacznik.py: subskrypcja A, B, off, bledy i status (z logowaniem i blokada)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="przel_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.korzen = self.tmp / "korzen"
        (self.korzen / "_narzedzia").mkdir(parents=True)
        self.komunikaty = []
        for cel, nazwa, wartosc in (
            (wykonawcy, "KORZEN", self.korzen),
            (wykonawcy, "WYKONAWCY_PLIK", None),
            (przelacznik, "KORZEN", self.korzen),
            (przelacznik, "WYKONAWCY_PLIK", None),
            (przelacznik.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def _uruchom(self, *args, teraz=None):
        self.komunikaty.clear()
        return przelacznik.main(list(args), teraz=teraz)

    def test_przelacznik_a_b_off_i_bledy(self):
        # wlaczenie A
        self.assertEqual(self._uruchom("subskrypcja", "A"), 0)
        cfg = json.loads((self.korzen / "_narzedzia" / "wykonawcy.json").read_text(encoding="utf-8"))
        self.assertIs(cfg["wlaczone"]["subskrypcja"], True)
        self.assertEqual(cfg["subskrypcja"]["konto"], "A")
        self.assertIn("konto A", self.komunikaty[-1])

        # zmiana na B (tez mala litera)
        self.assertEqual(self._uruchom("subskrypcja", "b"), 0)
        cfg = json.loads((self.korzen / "_narzedzia" / "wykonawcy.json").read_text(encoding="utf-8"))
        self.assertIs(cfg["wlaczone"]["subskrypcja"], True)
        self.assertEqual(cfg["subskrypcja"]["konto"], "B")

        # wylaczenie off
        self.assertEqual(self._uruchom("subskrypcja", "off"), 0)
        cfg = json.loads((self.korzen / "_narzedzia" / "wykonawcy.json").read_text(encoding="utf-8"))
        self.assertIs(cfg["wlaczone"]["subskrypcja"], False)
        self.assertIsNone(cfg["subskrypcja"]["konto"])

        # nieznane konto -> kod 2
        self.assertEqual(self._uruchom("subskrypcja", "C"), 2)

    def test_przelacznik_status_pokazuje_kolejnosc_konto_logowanie_i_blokade(self):
        self.assertEqual(self._uruchom("subskrypcja", "A"), 0)
        teraz = datetime(2026, 12, 1, 15, 0, 0).timestamp()
        do_iso = (datetime.fromtimestamp(teraz) + timedelta(minutes=45)).isoformat(timespec="seconds")
        wykonawcy.zapisz_blokade_subskrypcji(
            "A",
            {"reset": do_iso, "do": do_iso, "probka": "You've hit your weekly limit"},
            agent="agent_0027",
            id_="ZAD-999",
            model="opus",
            korzen=self.korzen,
            teraz=teraz,
        )

        with mock.patch.object(
            wykonawcy, "sprawdz_logowanie_subskrypcji",
            return_value={"ok": True, "metoda": "claude.ai", "email": "a@test.pl", "wygasa": "2026-12-31"},
        ):
            self.assertEqual(self._uruchom("status", teraz=teraz), 0)
        out = "\n".join(self.komunikaty)
        self.assertIn("kolejnosc: subskrypcja -> antigravity -> api", out)
        self.assertIn("wlaczone: subskrypcja=tak, antigravity=tak, api=tak", out)
        self.assertIn("konto A", out)
        self.assertIn("logowanie (A): ok (metoda: claude.ai", out)
        self.assertIn(f"blokada limitu (subskrypcja_A): aktywna do {do_iso}", out)

        # status po wylaczeniu
        self.assertEqual(self._uruchom("subskrypcja", "off"), 0)
        self.assertEqual(self._uruchom("status", teraz=teraz), 0)
        out_off = "\n".join(self.komunikaty)
        self.assertIn("subskrypcja: wylaczona, konto: brak", out_off)
        self.assertIn("subskrypcja_A", out_off)


if __name__ == "__main__":
    unittest.main()
