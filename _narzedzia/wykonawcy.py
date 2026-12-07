"""Wykonawcy paczek kolejki _gemini_lane: antigravity, subskrypcja (claude -p), api (sdk_run).

Konfiguracja: _narzedzia\\wykonawcy.json (brak pliku = wartosci domyslne).
Wykonawcy `subskrypcja` i `api` dziela wspolny przebieg (kopia robocza, przejecie, raport, patch,
MODEL.json, pula_<pas>.log, bramka i odbior), zeby format wyniku byl nieodroznialny od Antigravity.
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import czekaj  # noqa: E402
import ustawienia  # noqa: E402
import eksport  # noqa: E402
import pauza  # noqa: E402
import relay_antigravity as relay  # noqa: E402

KORZEN = None                      # None: czekaj.KORZEN (testy podmieniaja czekaj.KORZEN albo wykonawcy.KORZEN)
WYKONAWCY_PLIK = None              # None: <korzen>/_narzedzia/wykonawcy.json
SDK_RUN_DIR = ustawienia.SDK_RUN_DIR      # zewnetrzny uruchamiacz sdk_run.py (KOLEJKA_SDK_RUN)
SDK_RUN_PYTHON = SDK_RUN_DIR / ".venv" / "Scripts" / "python.exe"
SDK_RUN_PY = SDK_RUN_DIR / "sdk_run.py"

API_MAX_USD_LIMIT = 20.0
API_MAX_USD_DOMYSLNY = 20
API_MAX_TUR_LIMIT = 200
API_MAX_TUR_DOMYSLNY = 200
API_DOZWOLONE_MODELE = ("sonnet", "opus")
SUB_DOZWOLONE_MODELE = ("opus", "sonnet")
TERMINAL_TRYBY = ("zawsze", "repo")   # zawsze: Bash dla kazdej paczki; repo: tylko z repozytorium
SUB_LIMIT_DOMYSLNY_S = 60 * 60     # blokada konta na 60 min, gdy nie da sie odczytac czasu resetu
SUB_AUTH_TIMEOUT_S = 30.0
METODY_LOGOWANIA_SUB = ("claude.ai", "oauth_token")
ZMIENNE_KLUCZA_API = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
NARZEDZIA_PLIKOWE_SUB = ("Read", "Edit", "Write", "Glob", "Grep")
NARZEDZIA_SIECIOWE_SUB = ("WebSearch", "WebFetch")

ZNACZNIK_API = "WYKONAWCA_API"
ZNACZNIK_ANTIGRAVITY = "ROZMOWA_TRWA"
BLOKADA_CZEKAJ_S = 15.0
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NISKI_PRIORYTET = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
RE_TASK = re.compile(ustawienia.WZORZEC_ZADANIA)
RE_LIMIT_SUB = re.compile(
    r"You've hit your (?:session|weekly|Opus|Sonnet|5-hour|usage) limit|"
    r"hit your (?:session|weekly|Opus|Sonnet|5-hour|usage) limit|"
    r"credits_required|"
    r"rate_limit_error|"
    r"rate_limit_event[^\n]*rejected|"
    r"usage limit reached",
    re.I,
)
RE_RESET_GODZ_AMPM = re.compile(
    r"resets?(?:\s+at)?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b(?:\s*\(?(utc)\)?)?",
    re.I,
)
RE_RESET_GODZ_24 = re.compile(
    r"resets?(?:\s+at)?\s+(\d{1,2}):(\d{2})\b(?:\s*\(?(utc)\)?)?",
    re.I,
)

DOMYSLNA_KONFIGURACJA = {
    "kolejnosc": ["subskrypcja", "antigravity", "api"],
    "wlaczone": {
        "antigravity": True,
        "subskrypcja": False,
        "api": True,
    },
    "subskrypcja": {
        "konto": None,
        "konta": {
            "A": {"config_dir": ustawienia.KONTA_SUBSKRYPCJI["A"]},
            "B": {"config_dir": ustawienia.KONTA_SUBSKRYPCJI["B"]},
        },
        "model_domyslny": "opus",
        "max_tur": 80,
        "timeout_min": 90,
        "terminal": "zawsze",
    },
    "api": {
        "model_domyslny": "opus",
        "max_usd": API_MAX_USD_DOMYSLNY,
        "max_tur": API_MAX_TUR_DOMYSLNY,
        "terminal": "zawsze",
    },
}

POWOD_KODU = {
    4: "kolejka nie odbiera",
    5: "wyczerpane limity Antigravity",
}


def _korzen(korzen=None):
    return Path(korzen if korzen is not None else (KORZEN if KORZEN is not None else czekaj.KORZEN))


def sciezka_konfiguracji(korzen=None, sciezka=None):
    if sciezka is not None:
        return Path(sciezka)
    if WYKONAWCY_PLIK is not None:
        return Path(WYKONAWCY_PLIK)
    return _korzen(korzen) / "_narzedzia" / "wykonawcy.json"


def wczytaj_konfiguracje(korzen=None, sciezka=None):
    """Wczytuje wykonawcy.json; brak pliku albo brakujace pola = wartosci domyslne."""
    wynik = copy.deepcopy(DOMYSLNA_KONFIGURACJA)
    plik = sciezka_konfiguracji(korzen=korzen, sciezka=sciezka)
    if not plik.is_file():
        return wynik
    try:
        dane = json.loads(plik.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return wynik
    if not isinstance(dane, dict):
        return wynik
    if isinstance(dane.get("kolejnosc"), list):
        kol = [str(x).strip().lower() for x in dane["kolejnosc"] if str(x).strip()]
        if kol:
            wynik["kolejnosc"] = kol
    if isinstance(dane.get("wlaczone"), dict):
        for k, v in dane["wlaczone"].items():
            wynik["wlaczone"][str(k).strip().lower()] = bool(v)
    if isinstance(dane.get("subskrypcja"), dict):
        sub_cfg = dane["subskrypcja"]
        if "konto" in sub_cfg:
            konto_raw = sub_cfg.get("konto")
            wynik["subskrypcja"]["konto"] = str(konto_raw).strip() if konto_raw else None
        if isinstance(sub_cfg.get("konta"), dict):
            konta_ok = {}
            for k, v in sub_cfg["konta"].items():
                klucz = str(k).strip()
                if klucz and isinstance(v, dict) and isinstance(v.get("config_dir"), str) and v["config_dir"].strip():
                    konta_ok[klucz] = {"config_dir": v["config_dir"].strip()}
            wynik["subskrypcja"]["konta"] = konta_ok
        if isinstance(sub_cfg.get("model_domyslny"), str) and sub_cfg["model_domyslny"].strip():
            m = sub_cfg["model_domyslny"].strip().lower()
            wynik["subskrypcja"]["model_domyslny"] = m if m in SUB_DOZWOLONE_MODELE else "opus"
        if sub_cfg.get("max_tur") is not None:
            try:
                mt = int(sub_cfg["max_tur"])
                if mt > 0:
                    wynik["subskrypcja"]["max_tur"] = mt
            except (TypeError, ValueError):
                pass
        if sub_cfg.get("timeout_min") is not None:
            try:
                tm = float(sub_cfg["timeout_min"])
                if tm > 0:
                    wynik["subskrypcja"]["timeout_min"] = int(tm) if tm.is_integer() else tm
            except (TypeError, ValueError):
                pass
        wynik["subskrypcja"]["terminal"] = _tryb_terminala(sub_cfg)
    if isinstance(dane.get("api"), dict):
        api_cfg = dane["api"]
        if isinstance(api_cfg.get("model_domyslny"), str) and api_cfg["model_domyslny"].strip():
            m = api_cfg["model_domyslny"].strip().lower()
            wynik["api"]["model_domyslny"] = m if m in API_DOZWOLONE_MODELE else "opus"
        if api_cfg.get("max_usd") is not None:
            try:
                kw = float(api_cfg["max_usd"])
                if kw > 0:
                    wynik["api"]["max_usd"] = min(kw, API_MAX_USD_LIMIT)
            except (TypeError, ValueError):
                pass
        if api_cfg.get("max_tur") is not None and not isinstance(api_cfg["max_tur"], bool):
            try:
                mt = int(api_cfg["max_tur"])
                if mt > 0:
                    wynik["api"]["max_tur"] = min(mt, API_MAX_TUR_LIMIT)
            except (TypeError, ValueError):
                pass
        wynik["api"]["terminal"] = _tryb_terminala(api_cfg)
    if isinstance(dane.get("wiadra"), dict):
        wynik["wiadra"] = copy.deepcopy(dane["wiadra"])   # normalizuje wiadra.konfiguracja; przelacznik zachowuje
    return wynik


def _tryb_terminala(cfg_wyk):
    """Klucz `terminal` sekcji api/subskrypcja: 'zawsze' (domyslnie, takze przy zlej wartosci) albo 'repo'."""
    t = cfg_wyk.get("terminal") if isinstance(cfg_wyk, dict) else None
    t = str(t).strip().lower() if isinstance(t, str) else ""
    return t if t in TERMINAL_TRYBY else "zawsze"


def czy_terminal(op, cfg_wyk=None):
    """True, gdy wykonawca ma dac modelowi terminal (Bash): zawsze albo tylko paczkom z repozytorium."""
    return bool(op.get("repo")) or _tryb_terminala(cfg_wyk) == "zawsze"


def czy_obslugiwany(nazwa):
    """True dla zaimplementowanych wykonawcow."""
    return nazwa in ("antigravity", "subskrypcja", "api")


def nastepni_wykonawcy(cfg, po=None, tryb="auto"):
    """Lista nazw wykonawcow do wyprobowania (w kolejnosci)."""
    if tryb in ("antigravity", "subskrypcja", "api"):
        return [tryb] if po is None else []
    kolejnosc = list(cfg.get("kolejnosc") or DOMYSLNA_KONFIGURACJA["kolejnosc"])
    wlaczone = cfg.get("wlaczone") or {}
    if po is not None:
        if po in kolejnosc:
            kolejnosc = kolejnosc[kolejnosc.index(po) + 1:]
        else:
            kolejnosc = []
    return [n for n in kolejnosc if wlaczone.get(n, False)]


def kandydaci_auto(cfg):
    """Wlaczeni wykonawcy w kolejnosci (tryb auto), ktorzy moga przejac paczke (subskrypcja tylko z kontem)."""
    return [n for n in nastepni_wykonawcy(cfg, po=None, tryb="auto") if czy_obslugiwany(n)
            and (n != "subskrypcja" or aktywne_konto_subskrypcji(cfg)[0])]


def przed_antigravity(cfg):
    """Wlaczeni wykonawcy wpisani w `kolejnosc` przed antigravity (subskrypcja tylko z poprawnym kontem)."""
    kolejnosc = list(cfg.get("kolejnosc") or DOMYSLNA_KONFIGURACJA["kolejnosc"])
    if "antigravity" in kolejnosc:
        kolejnosc = kolejnosc[:kolejnosc.index("antigravity")]
    wlaczone = cfg.get("wlaczone") or {}
    wynik = []
    for n in kolejnosc:
        if not wlaczone.get(n, False) or not czy_obslugiwany(n) or n in wynik:
            continue
        if n == "subskrypcja" and not aktywne_konto_subskrypcji(cfg)[0]:
            continue
        wynik.append(n)
    return wynik


def znajdz_konto_subskrypcji(cfg, konto=None):
    """Szuka wpisu konta w cfg['subskrypcja']['konta']. Zwraca (klucz, config_dir) albo (None, None)."""
    sub_cfg = cfg.get("subskrypcja") if isinstance(cfg, dict) else None
    if not isinstance(sub_cfg, dict):
        return None, None
    szukane = sub_cfg.get("konto") if konto is None else konto
    if not isinstance(szukane, str) or not szukane.strip():
        return None, None
    szukane_s = szukane.strip()
    konta = sub_cfg.get("konta") if isinstance(sub_cfg.get("konta"), dict) else {}
    dopasowany = None
    if szukane_s in konta:
        dopasowany = szukane_s
    else:
        for k in konta:
            if str(k).strip().lower() == szukane_s.lower():
                dopasowany = k
                break
    if dopasowany is None:
        return None, None
    wpis = konta.get(dopasowany)
    if not isinstance(wpis, dict):
        return None, None
    cfg_dir = str(wpis.get("config_dir") or "").strip()
    return (dopasowany, cfg_dir) if cfg_dir else (None, None)


def aktywne_konto_subskrypcji(cfg):
    """Zwraca (konto, config_dir), gdy subskrypcja jest wlaczona i ma poprawne konto; inaczej (None, None)."""
    if not isinstance(cfg, dict):
        return None, None
    if not (cfg.get("wlaczone") or {}).get("subskrypcja", False):
        return None, None
    return znajdz_konto_subskrypcji(cfg)


def wybierz_model_api(tekst_paczki, cfg_api=None):
    """Model dla sdk_run: 'sonnet' albo 'opus' na zamowienie w PACZKA.md; inaczej model_domyslny (domyslnie opus)."""
    zamowiony = relay.pole(tekst_paczki or "", "Model")
    if zamowiony:
        zl = zamowiony.lower()
        if "sonnet" in zl:
            return "sonnet"
        if "opus" in zl:
            return "opus"
    dom = str((cfg_api or {}).get("model_domyslny") or "opus").strip().lower()
    return dom if dom in API_DOZWOLONE_MODELE else "opus"


def wybierz_model_subskrypcji(tekst_paczki, cfg_sub=None):
    """Model dla claude -p: 'opus' domyslnie, 'sonnet' gdy paczka zamawia model z 'sonnet'; nigdy inny."""
    zamowiony = relay.pole(tekst_paczki or "", "Model")
    if zamowiony:
        zl = zamowiony.lower()
        if "sonnet" in zl:
            return "sonnet"
        if "opus" in zl:
            return "opus"
    dom = str((cfg_sub or {}).get("model_domyslny") or "opus").strip().lower()
    return dom if dom in SUB_DOZWOLONE_MODELE else "opus"


def wybierz_max_usd(max_usd_cli=None, cfg_api=None):
    """Limit USD dla sdk_run z CLI albo wykonawcy.json (domyslnie 20, zawsze w (0, 20])."""
    if max_usd_cli is not None:
        kw = float(max_usd_cli)
        if not (0 < kw <= API_MAX_USD_LIMIT):
            raise ValueError(f"--max-usd musi byc z zakresu (0, {API_MAX_USD_LIMIT:g}]")
        return kw
    try:
        kw = float((cfg_api or {}).get("max_usd", API_MAX_USD_DOMYSLNY))
    except (TypeError, ValueError):
        kw = float(API_MAX_USD_DOMYSLNY)
    if kw <= 0:
        kw = float(API_MAX_USD_DOMYSLNY)
    return min(kw, API_MAX_USD_LIMIT)


def wybierz_max_tur(cfg_api=None):
    """Limit tur dla sdk_run z wykonawcy.json (domyslnie 200, zawsze w [1, 200])."""
    raw = (cfg_api or {}).get("max_tur", API_MAX_TUR_DOMYSLNY)
    if isinstance(raw, bool):
        return API_MAX_TUR_DOMYSLNY
    try:
        mt = int(raw)
    except (TypeError, ValueError):
        mt = API_MAX_TUR_DOMYSLNY
    if mt <= 0:
        mt = API_MAX_TUR_DOMYSLNY
    return min(mt, API_MAX_TUR_LIMIT)


def numer_zadania(id_):
    m = RE_TASK.search(str(id_ or ""))
    return m.group(0) if m else None


def _loguj_wykonawce(korzen, agent, tekst):
    """Zapisuje zdarzenie do _logi/relay_<agent>.log i wypisuje przez eksport.wypisz."""
    linia = f"{datetime.now().isoformat(timespec='seconds')} [{agent}] {tekst}".replace("\n", " | ")
    try:
        log_dir = Path(korzen) / "_logi"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / f"relay_{agent}.log", "a", encoding="utf-8") as f:
            f.write(linia + "\n")
    except OSError:
        pass
    eksport.wypisz(tekst)


# ---------- srodowisko, auth, polecenie i blokady subskrypcji ----------

def srodowisko_subskrypcji(config_dir, baza_env=None):
    """Buduje srodowisko dla claude CLI: CLAUDE_CONFIG_DIR konta i brak zmiennych platnego API."""
    zrodlo = os.environ if baza_env is None else baza_env
    zakazane = {k.upper() for k in ZMIENNE_KLUCZA_API} | {"CLAUDE_CONFIG_DIR"}
    env = {k: v for k, v in zrodlo.items() if str(k).upper() not in zakazane}
    env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    return env


def znajdz_claude():
    """Znajduje binarke/skrypt Claude Code CLI przez shutil.which (na Windows zwykle claude.cmd)."""
    sciezka = shutil.which("claude")
    if sciezka:
        return sciezka
    if os.name == "nt":
        return shutil.which("claude.cmd")
    return None


def uruchom_claude(cmd, cwd=None, env=None, stdin_tekst=None, timeout_s=None):
    """Uruchamia claude CLI bez okna konsoli z nizszym priorytetem. Zwraca (kod, stdout, stderr)."""
    kw = dict(
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW | NISKI_PRIORYTET,
        timeout=timeout_s,
    )
    if stdin_tekst is None:
        kw["stdin"] = subprocess.DEVNULL
    else:
        kw["input"] = stdin_tekst
    r = subprocess.run(cmd, **kw)
    return r.returncode, r.stdout or "", r.stderr or ""


def _parsuj_json_wyjscia(stdout):
    """Parsuje pojedynczy obiekt JSON ze stdout (pelny tekst albo ostatnia linia JSON)."""
    tekst = (stdout or "").strip()
    if not tekst:
        return {}
    try:
        dane = json.loads(tekst)
        if isinstance(dane, dict):
            return dane
    except ValueError:
        pass
    for linia in reversed(tekst.splitlines()):
        linia = linia.strip()
        if not linia.startswith("{"):
            continue
        try:
            dane = json.loads(linia)
            if isinstance(dane, dict):
                return dane
        except ValueError:
            continue
    return {}


def sprawdz_logowanie_subskrypcji(config_dir, claude_exe=None):
    """Sprawdza `claude auth status --json` dla konta. Wymaga metody subskrypcyjnej."""
    exe = claude_exe or znajdz_claude()
    if not exe:
        return {"ok": False, "metoda": None, "zalogowany": False, "powod": "brak claude w PATH"}
    env = srodowisko_subskrypcji(config_dir)
    try:
        kod, stdout, stderr = uruchom_claude(
            [str(exe), "auth", "status", "--json"],
            env=env,
            timeout_s=SUB_AUTH_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return {
            "ok": False,
            "metoda": None,
            "zalogowany": False,
            "powod": f"blad claude auth status: {type(e).__name__}: {e}",
        }
    dane = _parsuj_json_wyjscia(stdout)
    metoda = str(dane.get("authMethod") or "").strip()
    zalogowany = dane.get("loggedIn")
    wynik = {
        "ok": False,
        "metoda": metoda or None,
        "zalogowany": zalogowany,
        "email": dane.get("email"),
        "wygasa": dane.get("loginExpiresAt"),
        "powod": "",
        "surowe": dane,
    }
    if kod != 0:
        szcz = (stderr or stdout or "").strip()[:200]
        wynik["powod"] = f"kod {kod}" + (f": {szcz}" if szcz else "")
        return wynik
    if not dane:
        wynik["powod"] = "brak poprawnego JSON z claude auth status"
        return wynik
    if zalogowany is False:
        wynik["powod"] = "konto niezalogowane (loggedIn=false)"
        return wynik
    if metoda.lower() not in METODY_LOGOWANIA_SUB:
        wynik["powod"] = f"niesubskrypcyjna metoda logowania ({metoda or 'brak'})"
        return wynik
    wynik["ok"] = True
    return wynik


def zbuduj_komende_claude(claude_exe, model_sub, op, add_dirs=(), terminal=None):
    """Buduje argumenty dla `claude -p` (wylacznie opcje potwierdzone w --help v2.1.333).

    Uwaga: `--max-turns` nie istnieje w `claude --help`/`claude -p --help` w wersji 2.1.333,
    dlatego nie jest przekazywane w linii polecen (limit czasu egzekwuje timeout procesu).
    `terminal`: 'zawsze' albo 'repo' (klucz subskrypcja.terminal); None = Bash tylko dla paczek z repozytorium.
    """
    narzedzia = list(NARZEDZIA_PLIKOWE_SUB)
    if op.get("repo") or terminal == "zawsze":
        narzedzia.append("Bash")
    if op.get("siec"):
        narzedzia.extend(NARZEDZIA_SIECIOWE_SUB)
    narzedzia_txt = ",".join(narzedzia)
    cmd = [
        str(claude_exe),
        "-p",
        "--model", model_sub,
        "--safe-mode",
        "--permission-mode", "dontAsk",
        "--permission-prompts", "none",
        "--tools", narzedzia_txt,
        "--allowedTools", narzedzia_txt,
        "--no-session-persistence",
        "--output-format", "json",
    ]
    for d in add_dirs or ():
        cmd += ["--add-dir", str(d)]
    return cmd


def _wyciagnij_tokeny(dane):
    """Zbiera liczbe tokenow z pola `usage` albo `modelUsage` JSON-a Claude CLI."""
    pola = (
        ("input", ("input_tokens", "inputTokens")),
        ("output", ("output_tokens", "outputTokens")),
        ("cache_read", ("cache_read_input_tokens", "cacheReadInputTokens")),
        ("cache_creation", ("cache_creation_input_tokens", "cacheCreationInputTokens")),
    )
    usage = dane.get("usage")
    if isinstance(usage, dict) and usage:
        wynik = {}
        for nazwa, klucze in pola:
            for k in klucze:
                if isinstance(usage.get(k), (int, float)):
                    wynik[nazwa] = int(usage[k])
                    break
        if wynik:
            return wynik
    model_usage = dane.get("modelUsage")
    if isinstance(model_usage, dict) and model_usage:
        sumy = {}
        for wpis in model_usage.values():
            if not isinstance(wpis, dict):
                continue
            for nazwa, klucze in pola:
                for k in klucze:
                    if isinstance(wpis.get(k), (int, float)):
                        sumy[nazwa] = sumy.get(nazwa, 0) + int(wpis[k])
                        break
        if sumy:
            return sumy
    return None


def _parsuj_wynik_claude(stdout, model_domyslny):
    """Wyciaga pola wyniku z JSON-a `claude -p --output-format json`."""
    dane = _parsuj_json_wyjscia(stdout)
    bledy_raw = dane.get("errors")
    if isinstance(bledy_raw, list):
        bledy = [str(x) for x in bledy_raw if x is not None and str(x).strip()]
    elif isinstance(bledy_raw, str) and bledy_raw.strip():
        bledy = [bledy_raw.strip()]
    else:
        bledy = []
    model_usage = dane.get("modelUsage")
    model_uzyty = None
    if isinstance(model_usage, dict):
        for k in model_usage:
            if str(k).strip():
                model_uzyty = str(k).strip()
                break
    if not model_uzyty:
        model_uzyty = str(dane.get("model") or model_domyslny)
    try:
        tury = int(dane.get("num_turns") or 0)
    except (TypeError, ValueError):
        tury = 0
    koszt_raw = dane.get("total_cost_usd")
    koszt_nom = round(float(koszt_raw), 6) if isinstance(koszt_raw, (int, float)) else None
    tresc = dane.get("result") if isinstance(dane.get("result"), str) else ""
    return {
        "ma_json": bool(dane),
        "is_error": bool(dane.get("is_error")),
        "subtype": dane.get("subtype"),
        "result": tresc,
        "errors": bledy,
        "num_turns": tury,
        "koszt_nominalny_usd": koszt_nom,
        "tokeny": _wyciagnij_tokeny(dane),
        "model": model_uzyty,
        "session_id": dane.get("session_id"),
        "resets_at": dane.get("resetsAt") or dane.get("resets_at"),
        "error_code": dane.get("errorCode") or dane.get("error_code"),
        "surowe": dane,
    }


def klucz_blokady_subskrypcji(konto):
    return f"subskrypcja_{str(konto).strip()}"


def _plik_pul(korzen=None):
    return _korzen(korzen) / "_logi" / "pule.json"


def wczytaj_pule_lokalne(korzen=None):
    try:
        dane = json.loads(_plik_pul(korzen).read_text(encoding="utf-8-sig"))
        return dane if isinstance(dane, dict) else {}
    except (OSError, ValueError):
        return {}


def blokada_subskrypcji(konto, korzen=None, teraz=None):
    """Zwraca wpis blokady z _logi/pule.json, jesli konto jest zablokowane (teraz < do); inaczej None."""
    if not konto:
        return None
    pule = wczytaj_pule_lokalne(korzen)
    return relay.pula_wyczerpana(pule, klucz_blokady_subskrypcji(konto), teraz=teraz)


def zapisz_blokade_subskrypcji(konto, limit_info, agent=None, id_=None, model=None, korzen=None, teraz=None):
    """Zapisuje blokade subskrypcja_<konto> w _logi/pule.json (atomowo, bez ruszania innych wpisow)."""
    teraz_ts = time.time() if teraz is None else float(teraz)
    plik = _plik_pul(korzen)
    pule = wczytaj_pule_lokalne(korzen)
    klucz = klucz_blokady_subskrypcji(konto)
    wpis = {
        "wyczerpana": datetime.fromtimestamp(teraz_ts).isoformat(timespec="seconds"),
        "konto": str(konto).strip(),
        "model": model,
        "reset": limit_info.get("reset"),
        "do": limit_info.get("do"),
        "probka": limit_info.get("probka", ""),
        "pas": agent,
        "paczka": id_,
    }
    pule[klucz] = wpis
    try:
        plik.parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik, pule)
        return wpis
    except OSError:
        return None


def _parsuj_reset_subskrypcji(tekst, resets_at, teraz_ts):
    """Wyciaga czas resetu limitu (ISO) z pola resetsAt albo komunikatu CLI; zwraca ISO albo None."""
    if isinstance(resets_at, (int, float)) and resets_at > 0:
        ts = float(resets_at) / 1000.0 if float(resets_at) > 1e12 else float(resets_at)
        if ts > teraz_ts:
            return datetime.fromtimestamp(ts).isoformat(timespec="seconds")
    if isinstance(resets_at, str) and resets_at.strip():
        ts = relay._czas_na_ts(resets_at)
        if ts is not None and ts > teraz_ts:
            return resets_at.strip()
    if not tekst:
        return None
    reset = relay._parsuj_reset(tekst, teraz_ts)
    if reset:
        ts = relay._czas_na_ts(reset)
        if ts is not None and ts > teraz_ts:
            return reset
    m = RE_RESET_GODZ_AMPM.search(tekst)
    if m:
        godz = int(m.group(1))
        minuta = int(m.group(2) or 0)
        ampm = m.group(3).lower()
        jest_utc = bool(m.group(4))
        if 1 <= godz <= 12 and 0 <= minuta < 60:
            if ampm == "pm" and godz < 12:
                godz += 12
            if ampm == "am" and godz == 12:
                godz = 0
            return _najblizsza_godzina_iso(godz, minuta, teraz_ts, jest_utc)
    m24 = RE_RESET_GODZ_24.search(tekst)
    if m24:
        godz, minuta = int(m24.group(1)), int(m24.group(2))
        jest_utc = bool(m24.group(3))
        if 0 <= godz <= 23 and 0 <= minuta < 60:
            return _najblizsza_godzina_iso(godz, minuta, teraz_ts, jest_utc)
    return None


def _najblizsza_godzina_iso(godz, minuta, teraz_ts, jest_utc=False):
    if jest_utc:
        baza = datetime.fromtimestamp(teraz_ts, tz=timezone.utc)
        kand = baza.replace(hour=godz, minute=minuta, second=0, microsecond=0)
        if kand.timestamp() <= teraz_ts:
            kand += timedelta(days=1)
        return kand.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    baza = datetime.fromtimestamp(teraz_ts)
    kand = baza.replace(hour=godz, minute=minuta, second=0, microsecond=0)
    if kand.timestamp() <= teraz_ts:
        kand += timedelta(days=1)
    return kand.isoformat(timespec="seconds")


def wykryj_limit_subskrypcji(kod, cli_info, stdout="", stderr="", teraz=None):
    """Wykrywa limit subskrypcji z wyjscia claude -p. Zwraca {reset, do, probka} albo None."""
    teraz_ts = time.time() if teraz is None else float(teraz)
    czesci = []
    if cli_info.get("result"):
        czesci.append(cli_info["result"])
    if cli_info.get("errors"):
        czesci.extend(cli_info["errors"])
    if cli_info.get("error_code"):
        czesci.append(str(cli_info["error_code"]))
    if stderr:
        czesci.append(stderr)
    if not cli_info.get("ma_json") and stdout:
        czesci.append(stdout)
    tekst = " ".join(c.strip() for c in czesci if c and c.strip())

    blad_wyjscia = (
        kod != 0
        or bool(cli_info.get("is_error"))
        or str(cli_info.get("error_code") or "").lower() == "credits_required"
        or (cli_info.get("subtype") not in (None, "", "success"))
    )
    trafienie = RE_LIMIT_SUB.search(tekst) if tekst else None
    bez_tur_limit = (
        not blad_wyjscia
        and trafienie is not None
        and (not cli_info.get("ma_json") or cli_info.get("num_turns", 0) == 0)
    )
    if not ((blad_wyjscia and trafienie is not None) or bez_tur_limit):
        return None

    reset = _parsuj_reset_subskrypcji(tekst, cli_info.get("resets_at"), teraz_ts)
    do_iso = reset or (
        datetime.fromtimestamp(teraz_ts) + timedelta(seconds=SUB_LIMIT_DOMYSLNY_S)
    ).isoformat(timespec="seconds")
    probka = re.sub(r"\s+", " ", tekst).strip()[:300]
    return {"reset": reset, "do": do_iso, "probka": probka}


# ---------- ochrona przed podwojnym wykonaniem ----------

def _sciezki_stanu(lane, agent):
    sciezki = [Path(lane) / f"relay_stan_{agent}.json"]
    env_dir = os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR")
    if env_dir:
        p = Path(env_dir) / f"relay_stan_{agent}.json"
        if p != sciezki[0]:
            sciezki.append(p)
    return sciezki


def _wczytaj_json_dict(sciezka):
    try:
        d = json.loads(Path(sciezka).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _foldery_wyniku(lane, id_):
    out = Path(lane) / "output"
    if not out.is_dir():
        return []
    return sorted(d for d in out.glob(f"{id_}_*") if d.is_dir())


def _jest_wynikiem_limitu(folder):
    done = Path(folder) / "DONE.json"
    if not done.is_file():
        return False
    return _wczytaj_json_dict(done).get("status") == "limit"


def _antigravity_trwa(lane, agent, id_, teraz=None):
    """True, jesli paczka ma juz rozmowe w Antigravity, wynik (inny niz limit) albo innego wykonawce."""
    teraz = time.time() if teraz is None else teraz
    lane = Path(lane)
    paczka_dir = lane / "input" / id_
    if (paczka_dir / ZNACZNIK_API).is_file():
        dane_z = _wczytaj_json_dict(paczka_dir / ZNACZNIK_API)
        kto = dane_z.get("wykonawca") or "api"
        return True, f"paczka juz przejeta przez wykonawce {kto}"

    foldery = _foldery_wyniku(lane, id_)
    wszystkie_limit = bool(foldery) and all(_jest_wynikiem_limitu(f) for f in foldery)
    for f in foldery:
        done = f / "DONE.json"
        if not done.is_file():
            return True, f"paczka juz w toku ({f.name} bez DONE.json)"
        if not _jest_wynikiem_limitu(f):
            return True, f"wynik paczki juz istnieje ({f.name})"

    if wszystkie_limit:
        return False, None

    znacznik_ag = paczka_dir / ZNACZNIK_ANTIGRAVITY
    if znacznik_ag.is_file():
        dane = _wczytaj_json_dict(znacznik_ag)
        start = dane.get("start")
        try:
            wiek = teraz - float(start) if start is not None else teraz - znacznik_ag.stat().st_mtime
        except (OSError, TypeError, ValueError):
            wiek = 0
        if wiek < relay.PONOW_PO_S:
            return True, "rozmowa w Antigravity juz trwa (znacznik paczki)"

    for stan_plik in _sciezki_stanu(lane, agent):
        stan = _wczytaj_json_dict(stan_plik)
        if not stan:
            continue
        rozmowy = stan.get("_rozmowy") if isinstance(stan.get("_rozmowy"), dict) else {}
        for info in rozmowy.values():
            if not isinstance(info, dict) or info.get("limit"):
                continue
            if id_ in (info.get("paczki") or []):
                try:
                    wiek = teraz - float(info.get("start", 0))
                except (TypeError, ValueError):
                    wiek = 0
                if wiek < relay.PONOW_PO_S:
                    return True, "rozmowa w Antigravity juz trwa (stan relaya)"
        ts = stan.get(id_)
        wyk_api = stan.get("_wykonawca_api") if isinstance(stan.get("_wykonawca_api"), dict) else {}
        if isinstance(ts, (int, float)) and id_ not in wyk_api and teraz - ts < relay.START_S:
            return True, "paczka niedawno wyzwolona przez relay"

    return False, None


BLAD_BLOKADY = "nie udalo sie zajac blokady relay.lock"


def _zajmij_blokade_z_czekaniem(lane, limit_s=BLOKADA_CZEKAJ_S):
    koniec = time.monotonic() + max(0.0, float(limit_s))
    while True:
        if relay.zajmij_blokade_pasa(lane):
            return True
        if time.monotonic() >= koniec:
            return False
        time.sleep(0.2)


def _przenies_foldery_limitu(lane, id_, teraz):
    """Przenosi foldery wyniku ze statusem limit do output/_limit, zwraca [(cel, oryginal)]."""
    out = Path(lane) / "output"
    kat_limit = out / "_limit"
    hms = datetime.fromtimestamp(teraz).strftime("%H%M%S")
    przeniesione = []
    for f in _foldery_wyniku(lane, id_):
        if not _jest_wynikiem_limitu(f):
            continue
        kat_limit.mkdir(parents=True, exist_ok=True)
        cel = kat_limit / f"{f.name}_{hms}"
        nr = 1
        while cel.exists():
            cel = kat_limit / f"{f.name}_{hms}_{nr}"
            nr += 1
        shutil.move(str(f), str(cel))
        przeniesione.append((cel, f))
    return przeniesione


def przejmij_paczke(lane, agent, id_, model_wyk, wykonawca="api", konto=None, teraz=None, lokalna=None):
    """Atomowo (pod relay.lock) przejmuje paczke dla wykonawcy zewnetrznego (subskrypcja/api).
    `lokalna`: czy paczka zajmuje miejsce pracy lokalnej (wiadra.py; None = pole nie trafia do znacznika).
    Zwraca (wynik_dir, przeniesione_limity, None) albo (None, [], powod_odmowy)."""
    teraz = time.time() if teraz is None else teraz
    lane = Path(lane)
    if not _zajmij_blokade_z_czekaniem(lane):
        return None, [], BLAD_BLOKADY
    try:
        zajeta, powod = _antigravity_trwa(lane, agent, id_, teraz=teraz)
        if zajeta:
            return None, [], powod
        przeniesione = _przenies_foldery_limitu(lane, id_, teraz)
        data_txt = datetime.fromtimestamp(teraz).strftime("%Y-%m-%d")
        wynik_dir = lane / "output" / f"{id_}_{data_txt}"
        wynik_dir.mkdir(parents=True, exist_ok=True)

        znacznik = lane / "input" / id_ / ZNACZNIK_API
        znacznik.parent.mkdir(parents=True, exist_ok=True)
        dane_znacznika = {
            "wykonawca": wykonawca,
            "pid": os.getpid(),
            "start": datetime.fromtimestamp(teraz).isoformat(timespec="seconds"),
            "model": model_wyk,
            "folder": wynik_dir.name,
        }
        if konto:
            dane_znacznika["konto"] = konto
        if lokalna is not None:
            dane_znacznika["lokalna"] = bool(lokalna)
        eksport.zapisz_json(znacznik, dane_znacznika)

        stan_plik = lane / f"relay_stan_{agent}.json"
        stan = _wczytaj_json_dict(stan_plik)
        stan[id_] = teraz
        stan.setdefault("_wykonawca_api", {})[id_] = {
            "wykonawca": wykonawca,
            "pid": os.getpid(),
            "start": teraz,
            "folder": wynik_dir.name,
        }
        eksport.zapisz_json(stan_plik, stan)
        return wynik_dir, przeniesione, None
    finally:
        relay.zwolnij_blokade_pasa(lane)


def przejmij_paczke_api(lane, agent, id_, model_api, teraz=None):
    """Alias zgodnosci dla przejmij_paczke z wykonawca='api'."""
    return przejmij_paczke(lane, agent, id_, model_api, wykonawca="api", teraz=teraz)


def zwolnij_przejecie(lane, agent, id_, wynik_dir, przeniesione_limity, sukces, wyczysc_wynik=False):
    """Sprzata znacznik WYKONAWCA_API; przy niepowodzeniu przywraca stan sprzed przejecia."""
    lane = Path(lane)
    ma_blokade = _zajmij_blokade_z_czekaniem(lane, limit_s=5.0)
    try:
        znacznik = lane / "input" / id_ / ZNACZNIK_API
        try:
            if znacznik.is_file():
                znacznik.unlink()
        except OSError:
            pass

        ma_done = wynik_dir is not None and (Path(wynik_dir) / "DONE.json").is_file()
        cofnij = not sukces and (wyczysc_wynik or not ma_done)
        stan_plik = lane / f"relay_stan_{agent}.json"
        stan = _wczytaj_json_dict(stan_plik)
        wyk_api = stan.get("_wykonawca_api") if isinstance(stan.get("_wykonawca_api"), dict) else {}
        wyk_api.pop(id_, None)
        if not wyk_api:
            stan.pop("_wykonawca_api", None)
        if cofnij:
            stan.pop(id_, None)
        if stan_plik.is_file() or stan:
            try:
                eksport.zapisz_json(stan_plik, stan)
            except OSError:
                pass

        if cofnij:
            if wynik_dir is not None and os.path.lexists(wynik_dir):
                try:
                    eksport.usun(wynik_dir, lane)
                except Exception:
                    pass
            for cel, oryginal in przeniesione_limity or ():
                try:
                    if Path(cel).exists() and not Path(oryginal).exists():
                        shutil.move(str(cel), str(oryginal))
                except OSError:
                    pass
    finally:
        if ma_blokade:
            relay.zwolnij_blokade_pasa(lane)


def zwolnij_przejecie_api(lane, agent, id_, wynik_dir, przeniesione_limity, sukces):
    """Alias zgodnosci dla zwolnij_przejecie."""
    zwolnij_przejecie(lane, agent, id_, wynik_dir, przeniesione_limity, sukces, wyczysc_wynik=False)


# ---------- przygotowanie polecenia, narzedzia repo i wynik ----------

def _generuj_instrukcje(agent, lane, pas, id_, op, model_wyk, korzen):
    """Zapewnia aktualny plik <pas>/INSTRUKCJA.md i zwraca jego tresc."""
    prompt_plik = korzen / "_narzedzia" / "prompt_antigravity.md"
    if not prompt_plik.is_file():
        prompt_plik = Path(__file__).with_name("prompt_antigravity.md")
    try:
        t = prompt_plik.read_text(encoding="utf-8")
        if "\n---" in t:
            t = t[t.index("\n---") + 4:]
        t = t.strip().replace("{FOLDER_PASA}", str(Path(lane))).replace("agent_0015", agent)
        nowy_3a = relay.sekcja_testow(pas=pas, bez_repo=not bool(pas.get("zrodlo")))
        if nowy_3a is not None:
            t = relay.RE_KROK_3A.sub(lambda _m: nowy_3a, t, count=1)
        instr_plik = Path(lane) / "INSTRUKCJA.md"
        try:
            stary = instr_plik.read_text(encoding="utf-8")
        except OSError:
            stary = None
        if stary != t + "\n":
            instr_plik.write_text(t + "\n", encoding="utf-8")
        return t
    except OSError:
        instr_plik = Path(lane) / "INSTRUKCJA.md"
        if instr_plik.is_file():
            return instr_plik.read_text(encoding="utf-8-sig")
        return ""


def zbuduj_polecenie_sdk(agent, lane, pas, id_, op, model_wyk, wynik_dir, korzen):
    """Sklada polecenie dla wykonawcy (sdk_run / claude -p) z INSTRUKCJA.md pasa i PACZKA.md paczki."""
    lane = Path(lane)
    wynik_dir = Path(wynik_dir)
    instrukcja = _generuj_instrukcje(agent, lane, pas, id_, op, model_wyk, korzen)
    paczka_plik = lane / "input" / id_ / "PACZKA.md"
    paczka_tresc = paczka_plik.read_text(encoding="utf-8-sig") if paczka_plik.is_file() else ""

    tryb_opisu = relay._opis_w_prompcie(id_, op, bez_repo=not op.get("repo"))
    sciezki = [
        f"- Folder pasa: `{lane}`",
        f"- Folder paczki (tylko do odczytu): `{lane / 'input' / id_}`",
        f"- Folder wyniku (juz utworzony): `{wynik_dir}`",
    ]
    if op.get("repo"):
        sciezki.append(f"- Kopia robocza repozytorium: `{lane / 'prace' / id_ / 'repo'}`")
        sciezki.append(f"- BAZA.json kopii (tylko do odczytu): `{lane / 'prace' / id_ / 'BAZA.json'}`")
        if op.get("baza"):
            tb = lane / "TESTY_BAZA" / op["baza"]
            if tb.is_dir():
                sciezki.append(f"- TESTY_BAZA (tylko do odczytu): `{tb}`")

    czesci = [
        f"In this run process ONLY these packages: {tryb_opisu}.",
        f"In DONE.json set the field model to: {model_wyk}",
        "",
        "Konkretne sciezki tej paczki:",
        *sciezki,
        "",
        "=== INSTRUKCJA.md ===",
        instrukcja,
        "",
        "=== PACZKA.md ===",
        paczka_tresc,
    ]
    return "\n".join(czesci).strip() + "\n"


def uruchom_sdk_run(cmd, timeout_s=None):
    """Uruchamia sdk_run jako podproces bez okna konsoli. Zwraca (kod, stdout, stderr)."""
    r = subprocess.run(
        cmd,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW | NISKI_PRIORYTET,
        timeout=timeout_s,
    )
    return r.returncode, r.stdout or "", r.stderr or ""


def _parsuj_wynik_sdk(stdout):
    for linia in reversed((stdout or "").splitlines()):
        linia = linia.strip()
        if not linia.startswith("{"):
            continue
        try:
            d = json.loads(linia)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return {}


def _zmiany_w_repo(repo_dir):
    r = eksport.git("-C", str(repo_dir), "status", "--porcelain")
    if r.returncode != 0:
        return []
    pliki = []
    for linia in r.stdout.splitlines():
        if len(linia) > 3:
            pliki.append(linia[3:].strip())
    return pliki


def _wyczysc_repo_po_bledzie(repo_dir):
    repo_dir = Path(repo_dir)
    if (repo_dir / ".git").exists():
        eksport.git("-C", str(repo_dir), "reset", "--hard")
        eksport.git("-C", str(repo_dir), "clean", "-fd")


def _zapisz_patch_i_wyczysc(repo_dir, wynik_dir, typ, wymus=False):
    """Dla paczek z repo: jesli w kopii zostaly zmiany, zapisuje zmiany.patch (dla kod) i czysci kopie."""
    repo_dir = Path(repo_dir)
    wynik_dir = Path(wynik_dir)
    if not (repo_dir / ".git").exists():
        return []
    zmienione = _zmiany_w_repo(repo_dir)
    patch_plik = wynik_dir / "zmiany.patch"
    if typ == "kod" and zmienione:
        ma_patch = patch_plik.is_file() and patch_plik.stat().st_size > 0
        if wymus or not ma_patch:
            eksport.git("-C", str(repo_dir), "add", "-A")
            r = subprocess.run(
                ["git", "-C", str(repo_dir), "diff", "--cached", "--binary"],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
                timeout=300,
            )
            if r.returncode == 0:
                patch_plik.write_bytes(r.stdout or b"")
    if zmienione:
        eksport.git("-C", str(repo_dir), "reset", "--hard")
        eksport.git("-C", str(repo_dir), "clean", "-fd")
    return zmienione


def _pliki_w_wyniku(wynik_dir, repo_zmienione=None):
    wynik_dir = Path(wynik_dir)
    pozycje = []
    pliki_dir = wynik_dir / "pliki"
    if pliki_dir.is_dir():
        for p in sorted(pliki_dir.rglob("*")):
            if p.is_file():
                pozycje.append(f"pliki/{p.relative_to(pliki_dir).as_posix()}")
    patch_plik = wynik_dir / "zmiany.patch"
    if patch_plik.is_file() and patch_plik.stat().st_size > 0:
        pozycje.append(f"zmiany.patch ({patch_plik.stat().st_size} B)")
    for p in repo_zmienione or ():
        wpis = f"repo: {p}"
        if wpis not in pozycje:
            pozycje.append(wpis)
    return pozycje


def _pierwsze_zdanie(tekst, limit=260):
    for linia in (tekst or "").splitlines():
        s = linia.strip().lstrip("#").strip()
        if s and not s.startswith("[sdk_run:"):
            return s[:limit]
    return ""


def _uzupelnij_raport_i_done(
    wynik_dir, id_, op, model_uzyty, start_iso, kod_wyk, wynik_info, tekst_odp, repo_zmienione,
    etykieta_wyk="API (sdk_run)",
):
    """Dba o spojny RAPORT.md i DONE.json (w szczegolnosci kod 7 z sdk_run -> status czesciowo)."""
    wynik_dir = Path(wynik_dir)
    koniec_iso = datetime.now().isoformat(timespec="seconds")
    raport_plik = wynik_dir / "RAPORT.md"
    if not raport_plik.is_file() or not raport_plik.read_text(encoding="utf-8-sig", errors="replace").strip():
        tresc_bazowa = (tekst_odp or "").strip() or f"Bieg {etykieta_wyk} zakonczony kodem {kod_wyk}."
        raport_plik.write_text(f"# Raport paczki {id_}\n\n{tresc_bazowa}\n", encoding="utf-8")

    pozostale = _pliki_w_wyniku(wynik_dir, repo_zmienione)
    if kod_wyk == 7:
        podstatus = wynik_info.get("status") or "limit"
        koszt = wynik_info.get("cost_usd")
        koszt_txt = f", koszt {koszt:.4f} USD" if isinstance(koszt, (int, float)) else ""
        lista_txt = (
            "\n".join(f"- `{p}`" for p in pozostale) if pozostale
            else "- brak utworzonych lub zmienionych plikow"
        )
        dopisek = (
            f"\n\n## Przerwano limitem sdk_run (kod 7)\n\n"
            f"Bieg przez API zostal zatrzymany przez sdk_run przed pelnym zakonczeniem "
            f"(status: `{podstatus}`{koszt_txt}).\n\n"
            f"Co zostalo w plikach:\n{lista_txt}\n"
        )
        with open(raport_plik, "a", encoding="utf-8") as f:
            f.write(dopisek)

    done_plik = wynik_dir / "DONE.json"
    istniejacy = _wczytaj_json_dict(done_plik) if done_plik.is_file() else {}
    if kod_wyk == 7:
        status = "czesciowo"
        pods = istniejacy.get("podsumowanie") or _pierwsze_zdanie(tekst_odp)
        if pods:
            pods = f"Uciete limitem sdk_run (kod 7): {pods}"[:300]
        else:
            pods = "Bieg API (sdk_run) uciety limitem (kod 7); wynik czesciowy."
    else:
        status = istniejacy.get("status") or "ok"
        pods = (istniejacy.get("podsumowanie") or _pierwsze_zdanie(tekst_odp)
                or f"Wykonano przez {etykieta_wyk}.")[:300]

    done = {
        "id": istniejacy.get("id") or id_,
        "status": status,
        "podsumowanie": pods,
        "model": istniejacy.get("model") or model_uzyty,
        "baza": istniejacy.get("baza") if "baza" in istniejacy else op.get("baza"),
        "start": istniejacy.get("start") or start_iso,
        "koniec": istniejacy.get("koniec") or koniec_iso,
    }
    eksport.zapisz_json(done_plik, done)
    return done


def _zapisz_log_i_model(
    korzen, agent, id_, wynik_dir, op, model_zamowiony, wynik_info, powod,
    wykonawca="api", konto=None, zrodlo="sdk_run", pomiar=None,
):
    """Zapisuje MODEL.json i wpis do _logi/pula_<agent>.log dla wykonawcy (api albo subskrypcja).
    `pomiar`: odczyt temperatury przy starcie (wiadra.py) -> pola temp_c i cpu_proc wpisu (kalibracja)."""
    czas_iso = datetime.now().isoformat(timespec="seconds")
    model_uzyty = str(wynik_info.get("model") or model_zamowiony)
    try:
        wywolania = int(wynik_info.get("num_turns") or 0)
    except (TypeError, ValueError):
        wywolania = 0
    if wywolania <= 0:
        wywolania = 1
    uzyte = {model_uzyty: wywolania}

    model_dane = {
        "paczka": id_,
        "wykonawca": wykonawca,
        "zamowiony": model_zamowiony,
        "uzyte": uzyte,
        "powod": powod,
        "sesja": wynik_info.get("session_id"),
        "zrodlo": zrodlo,
        "czas": czas_iso,
    }
    wpis = {
        "czas": czas_iso,
        "wykonawca": wykonawca,
        "paczki": [id_],
        "model": model_zamowiony,
        "uzyte": uzyte,
        "wywolania": wywolania,
        "baza": op.get("baza"),
        "porownaj": op.get("porownaj"),
        "typ": op.get("typ"),
        "siec": bool(op.get("siec", False)),
        "powod": powod,
        "sesja": wynik_info.get("session_id"),
    }
    if konto:
        model_dane["konto"] = konto
        wpis["konto"] = konto
    if wynik_info.get("tokeny") is not None:
        model_dane["tokeny"] = wynik_info["tokeny"]
        wpis["tokeny"] = wynik_info["tokeny"]
    if wykonawca == "api":
        koszt_raw = wynik_info.get("cost_usd")
        koszt_usd = round(float(koszt_raw), 6) if isinstance(koszt_raw, (int, float)) else None
        model_dane["koszt_usd"] = koszt_usd
        wpis["koszt_usd"] = koszt_usd
    else:
        koszt_nom = wynik_info.get("koszt_nominalny_usd")
        model_dane["koszt_nominalny_usd"] = koszt_nom
        wpis["koszt_nominalny_usd"] = koszt_nom
    if isinstance(pomiar, dict):
        wpis["temp_c"] = pomiar.get("temp_c")
        wpis["cpu_proc"] = pomiar.get("cpu_proc")

    eksport.zapisz_json(Path(wynik_dir) / "MODEL.json", model_dane)

    log_dir = Path(korzen) / "_logi"
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / f"pula_{agent}.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(wpis, ensure_ascii=False) + "\n")
    return model_dane


# ---------- wspolny silnik wykonania (api i subskrypcja) ----------

def _wykonaj_wspolne(
    wykonawca,
    agent,
    id_,
    pas,
    pasy_plik,
    model_wyk,
    uruchom_backend,
    powod="",
    timeout_min=240,
    korzen=None,
    spij=time.sleep,
    konto=None,
    zrodlo="sdk_run",
    etykieta_wyk="API (sdk_run)",
    wyczysc_wynik_po_bledzie=False,
    lokalna=None,
    pomiar=None,
    dostarcz=True,
):
    """Wspolny przebieg dla wykonawcow zewnetrznych (kopia, przejecie, raport, patch, odbior).
    `dostarcz=False` (proces uruchomiony przez relay): bez czekaj.dostarcz_wynik i bez POWIADOMIONY;
    wynik trafia do agenta zwykla droga (bramka i odbior.py z relaya, _nowe.json)."""
    korzen_p = _korzen(korzen)
    lane = korzen_p / agent

    op = relay.opis_paczki(lane, id_, model_wyk, pas)
    info_bazowe = {"wykonawca": wykonawca, "model": model_wyk, "powod": powod}
    if konto:
        info_bazowe["konto"] = konto

    if "odmowa" in op:
        relay.odmow(agent, lane, id_, op["odmowa"])
        wynik_odm = czekaj.znajdz_wynik(lane, id_)
        if wynik_odm and dostarcz:
            czekaj.dostarcz_wynik(
                agent, id_, wynik_odm, pas=pas, pasy_plik=pasy_plik,
                timeout_min=timeout_min, spij=spij, wykonawca_info=info_bazowe,
            )
        return True, None
    if "blad" in op:
        return False, op["blad"]

    if op.get("repo") and pauza.aktywna(korzen=korzen_p):
        return False, "aktywna pauza ciezkiej pracy"

    wynik_dir, przeniesione, powod_odmowy = przejmij_paczke(
        lane, agent, id_, model_wyk, wykonawca=wykonawca, konto=konto, lokalna=lokalna,
    )
    if wynik_dir is None:
        return False, powod_odmowy

    sukces = False
    try:
        if op.get("repo"):
            dane_kopii = relay.zbuduj_kopie(agent, lane, pas, id_, op)
            if dane_kopii is None:
                # zbuduj_kopie wykrylo sekrety i zapisalo odmowe (status blokada)
                sukces = True
                wynik_odm = czekaj.znajdz_wynik(lane, id_) or wynik_dir
                if dostarcz:
                    czekaj.dostarcz_wynik(
                        agent, id_, wynik_odm, pas=pas, pasy_plik=pasy_plik,
                        timeout_min=timeout_min, spij=spij, wykonawca_info=info_bazowe,
                    )
                return True, None
            cwd_dir = lane / "prace" / id_ / "repo"
            add_dirs = [wynik_dir, lane / "input" / id_, lane / "prace" / id_]
            if op.get("baza"):
                tb = lane / "TESTY_BAZA" / op["baza"]
                if tb.is_dir():
                    add_dirs.append(tb)
        else:
            cwd_dir = wynik_dir
            add_dirs = [lane / "input" / id_]

        polecenie_tekst = zbuduj_polecenie_sdk(agent, lane, pas, id_, op, model_wyk, wynik_dir, korzen_p)
        start_iso = datetime.now().isoformat(timespec="seconds")

        ok_back, blad_back, kod_back, wynik_info, tekst_odp = uruchom_backend(
            op, cwd_dir, add_dirs, polecenie_tekst
        )
        if not ok_back:
            if op.get("repo"):
                _wyczysc_repo_po_bledzie(lane / "prace" / id_ / "repo")
            return False, blad_back

        repo_zmienione = []
        if op.get("repo"):
            repo_zmienione = _zapisz_patch_i_wyczysc(
                lane / "prace" / id_ / "repo", wynik_dir, op["typ"], wymus=(kod_back == 7)
            )

        model_uzyty = str(wynik_info.get("model") or model_wyk)
        _uzupelnij_raport_i_done(
            wynik_dir, id_, op, model_uzyty, start_iso, kod_back, wynik_info, tekst_odp,
            repo_zmienione, etykieta_wyk=etykieta_wyk,
        )
        model_dane = _zapisz_log_i_model(
            korzen_p, agent, id_, wynik_dir, op, model_wyk, wynik_info, powod,
            wykonawca=wykonawca, konto=konto, zrodlo=zrodlo, pomiar=pomiar,
        )
        sukces = True
    finally:
        zwolnij_przejecie(
            lane, agent, id_, wynik_dir, przeniesione, sukces,
            wyczysc_wynik=wyczysc_wynik_po_bledzie,
        )

    wyk_info = dict(info_bazowe)
    wyk_info["model_pelny"] = model_dane.get("uzyte")
    if wykonawca == "api":
        wyk_info["koszt_usd"] = model_dane.get("koszt_usd")
    if not dostarcz:
        return True, None
    czekaj.dostarcz_wynik(
        agent, id_, wynik_dir, pas=pas, pasy_plik=pasy_plik,
        timeout_min=timeout_min, spij=spij, wykonawca_info=wyk_info,
    )
    return True, None


def wykonaj_api(
    agent,
    id_,
    pas,
    pasy_plik,
    powod="",
    max_usd=None,
    timeout_min=240,
    cfg_wyk=None,
    korzen=None,
    spij=time.sleep,
    pomiar=None,
    dostarcz=True,
):
    """Wykonuje paczke przez sdk_run w tym samym formacie co Antigravity. Zwraca (sukces, opis_bledu).
    `pomiar`: odczyt temperatury przy starcie (zlec.py, wiadra.py) do wpisu w pula_<pas>.log."""
    korzen_p = _korzen(korzen)
    lane = korzen_p / agent
    cfg = cfg_wyk if cfg_wyk is not None else wczytaj_konfiguracje(korzen=korzen_p)
    api_cfg = cfg.get("api") or {}

    try:
        kwota_usd = wybierz_max_usd(max_usd, api_cfg)
    except ValueError as e:
        return False, str(e)
    max_tur = wybierz_max_tur(api_cfg)

    paczka_plik = lane / "input" / id_ / "PACZKA.md"
    tekst_paczki = paczka_plik.read_text(encoding="utf-8-sig") if paczka_plik.is_file() else ""
    model_api = wybierz_model_api(tekst_paczki, api_cfg)

    def _uruchom_sdk(op, cwd_dir, add_dirs, polecenie_tekst):
        with tempfile.TemporaryDirectory(prefix=f"sdk_{id_}_") as tmp_s:
            tmp_dir = Path(tmp_s)
            prompt_plik = tmp_dir / "polecenie.md"
            wynik_sdk_plik = tmp_dir / "wynik_sdk.md"
            prompt_plik.write_text(polecenie_tekst, encoding="utf-8")

            cmd = [
                str(SDK_RUN_PYTHON), "-I", str(SDK_RUN_PY), "run",
                "--prompt-file", str(prompt_plik),
                "--cwd", str(cwd_dir),
                "-m", model_api,
                "--agent", agent,
                "--max-usd", f"{kwota_usd:g}",
                "--max-turns", str(max_tur),
                "-o", str(wynik_sdk_plik),
                "--overwrite",
            ]
            task_id = numer_zadania(id_)
            if task_id:
                cmd += ["--task", task_id]
            if timeout_min is not None:
                t_min = max(1, min(240, int(round(float(timeout_min)))))
                cmd += ["--timeout-min", str(t_min)]
            for d in add_dirs:
                cmd += ["--add-dir", str(d)]
            if op.get("siec"):
                cmd.append("--allow-web")
            if czy_terminal(op, api_cfg):
                cmd.append("--allow-bash")

            timeout_s = max(60.0, float(timeout_min) * 60.0 + 120.0) if timeout_min is not None else None
            try:
                kod_sdk, stdout, stderr = uruchom_sdk_run(cmd, timeout_s=timeout_s)
            except (OSError, subprocess.SubprocessError) as e:
                return False, f"uruchomienie sdk_run nieudane: {type(e).__name__}: {e}", 1, {}, ""

            if kod_sdk not in (0, 7):
                szczegoly = (stderr or stdout or "").strip()[:300]
                return False, f"sdk_run kod {kod_sdk}: {szczegoly}", kod_sdk, {}, ""

            sdk_info = _parsuj_wynik_sdk(stdout)
            sdk_tekst = ""
            if wynik_sdk_plik.is_file():
                try:
                    sdk_tekst = wynik_sdk_plik.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    sdk_tekst = ""
            return True, None, kod_sdk, sdk_info, sdk_tekst

    return _wykonaj_wspolne(
        wykonawca="api",
        agent=agent,
        id_=id_,
        pas=pas,
        pasy_plik=pasy_plik,
        model_wyk=model_api,
        uruchom_backend=_uruchom_sdk,
        powod=powod,
        timeout_min=timeout_min,
        korzen=korzen_p,
        spij=spij,
        zrodlo="sdk_run",
        etykieta_wyk="API (sdk_run)",
        wyczysc_wynik_po_bledzie=False,
        lokalna=czy_terminal({"repo": bool(pas.get("zrodlo"))}, api_cfg),
        pomiar=pomiar,
        dostarcz=dostarcz,
    )


def wykonaj_subskrypcja(
    agent,
    id_,
    pas,
    pasy_plik,
    powod="",
    timeout_min=240,
    cfg_wyk=None,
    korzen=None,
    spij=time.sleep,
    teraz=None,
    pomiar=None,
    dostarcz=True,
):
    """Wykonuje paczke przez `claude -p` na skonfigurowanym koncie subskrypcji. Zwraca (sukces, opis_bledu)."""
    korzen_p = _korzen(korzen)
    lane = korzen_p / agent
    cfg = cfg_wyk if cfg_wyk is not None else wczytaj_konfiguracje(korzen=korzen_p)
    konto, config_dir = aktywne_konto_subskrypcji(cfg)
    if not konto or not config_dir:
        return False, "subskrypcja wylaczona albo brak poprawnego konta"

    blokada = blokada_subskrypcji(konto, korzen=korzen_p, teraz=teraz)
    if blokada:
        do_txt = blokada.get("do") or "?"
        _loguj_wykonawce(korzen_p, agent, f"subskrypcja {konto}: pominieta (blokada limitu do {do_txt})")
        return False, f"subskrypcja {konto}: blokada limitu do {do_txt}"

    claude_exe = znajdz_claude()
    if not claude_exe:
        _loguj_wykonawce(korzen_p, agent, f"subskrypcja {konto}: brak claude w PATH")
        return False, f"subskrypcja {konto}: brak claude w PATH"

    auth = sprawdz_logowanie_subskrypcji(config_dir, claude_exe=claude_exe)
    if not auth.get("ok"):
        szcz = auth.get("powod") or "brak subskrypcyjnego logowania"
        _loguj_wykonawce(korzen_p, agent, f"subskrypcja {konto}: brak logowania ({szcz})")
        return False, f"subskrypcja {konto}: brak logowania"

    sub_cfg = cfg.get("subskrypcja") or {}
    paczka_plik = lane / "input" / id_ / "PACZKA.md"
    tekst_paczki = paczka_plik.read_text(encoding="utf-8-sig") if paczka_plik.is_file() else ""
    model_sub = wybierz_model_subskrypcji(tekst_paczki, sub_cfg)

    limity_min = []
    for x in (sub_cfg.get("timeout_min"), timeout_min):
        try:
            if x is not None and float(x) > 0:
                limity_min.append(float(x))
        except (TypeError, ValueError):
            pass
    efekt_min = min(limity_min) if limity_min else float(DOMYSLNA_KONFIGURACJA["subskrypcja"]["timeout_min"])
    timeout_s = max(60.0, efekt_min * 60.0)
    env_sub = srodowisko_subskrypcji(config_dir)

    def _uruchom_sub(op, cwd_dir, add_dirs, polecenie_tekst):
        cmd = zbuduj_komende_claude(
            claude_exe, model_sub, op, add_dirs=add_dirs, terminal=_tryb_terminala(sub_cfg),
        )
        try:
            kod, stdout, stderr = uruchom_claude(
                cmd, cwd=cwd_dir, env=env_sub, stdin_tekst=polecenie_tekst, timeout_s=timeout_s,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return False, f"uruchomienie claude nieudane: {type(e).__name__}: {e}", 1, {}, ""

        cli_info = _parsuj_wynik_claude(stdout, model_sub)
        limit_info = wykryj_limit_subskrypcji(kod, cli_info, stdout=stdout, stderr=stderr, teraz=teraz)
        if limit_info:
            zapisz_blokade_subskrypcji(
                konto, limit_info, agent=agent, id_=id_, model=model_sub, korzen=korzen_p, teraz=teraz,
            )
            _loguj_wykonawce(
                korzen_p, agent,
                f"subskrypcja {konto}: wyczerpany limit (blokada do {limit_info['do']}); {limit_info['probka'][:160]}",
            )
            return False, f"limit subskrypcji {konto} (blokada do {limit_info['do']})", kod or 1, cli_info, ""

        if kod != 0 or cli_info.get("is_error"):
            szcz = " ".join(cli_info.get("errors") or []) or cli_info.get("result") or stderr or stdout
            szcz = re.sub(r"\s+", " ", (szcz or "")).strip()[:300]
            return False, f"claude CLI kod {kod}: {szcz}", kod or 1, cli_info, ""

        return True, None, kod, cli_info, cli_info.get("result") or ""

    return _wykonaj_wspolne(
        wykonawca="subskrypcja",
        agent=agent,
        id_=id_,
        pas=pas,
        pasy_plik=pasy_plik,
        model_wyk=model_sub,
        uruchom_backend=_uruchom_sub,
        powod=powod,
        timeout_min=timeout_min,
        korzen=korzen_p,
        spij=spij,
        konto=konto,
        zrodlo="claude_cli",
        etykieta_wyk=f"subskrypcja {konto} (claude -p)",
        wyczysc_wynik_po_bledzie=True,
        lokalna=True,
        pomiar=pomiar,
        dostarcz=dostarcz,
    )


def przelacz_po_bledzie(
    agent,
    id_,
    kod_poprzedni,
    pas,
    pasy_plik,
    max_usd=None,
    timeout_min=240,
    tryb="auto",
    cfg_wyk=None,
    korzen=None,
    spij=time.sleep,
):
    """Po kodzie 4 albo 5 z Antigravity probuje kolejnych wlaczonych wykonawcow; inaczej zwraca kod_poprzedni."""
    if kod_poprzedni not in (4, 5) or tryb != "auto":
        return kod_poprzedni
    korzen_p = _korzen(korzen)
    cfg = cfg_wyk if cfg_wyk is not None else wczytaj_konfiguracje(korzen=korzen_p)
    powod = POWOD_KODU.get(kod_poprzedni, f"kod {kod_poprzedni}")
    for nazwa in nastepni_wykonawcy(cfg, po="antigravity", tryb=tryb):
        if not czy_obslugiwany(nazwa):
            continue
        if nazwa == "subskrypcja":
            konto, _cfg_dir = aktywne_konto_subskrypcji(cfg)
            if not konto:
                continue
            eksport.wypisz(f"wykonawca: przejscie na subskrypcja {konto} (powod: {powod})")
            ok, blad = wykonaj_subskrypcja(
                agent, id_, pas, pasy_plik,
                powod=powod, timeout_min=timeout_min,
                cfg_wyk=cfg, korzen=korzen_p, spij=spij,
            )
            if ok:
                return 0
            if blad:
                eksport.wypisz(f"wykonawca subskrypcja {konto} nie powiodl sie: {blad}")
            continue
        if nazwa == "api":
            eksport.wypisz(f"wykonawca: przejscie na api (powod: {powod})")
            ok, blad = wykonaj_api(
                agent, id_, pas, pasy_plik,
                powod=powod, max_usd=max_usd, timeout_min=timeout_min,
                cfg_wyk=cfg, korzen=korzen_p, spij=spij,
            )
            if ok:
                return 0
            if blad:
                eksport.wypisz(f"wykonawca api nie powiodl sie: {blad}")
    return kod_poprzedni


# ---------- proces odlaczony uruchamiany przez relay ----------

POWOD_RELAYA = "relay: paczka bez czekajacego agenta"


def wykonaj_odlaczony(agent, id_, nazwa, korzen=None, pasy_plik=None, timeout_min=240):
    """Paczka bez czekajacego agenta u wykonawcy lokalnego: relay uruchamia
    `pythonw -I wykonawcy.py --wykonaj <pas> <ID> --wykonawca <nazwa>` i nie czeka. Proces przejmuje rezerwacje
    miejsca (wiadra.py), czeka na bezpiecznik termiczny jak zlec.py, wykonuje paczke bez dostarczania wyniku
    (wynik idzie zwykla droga: bramka, odbior.py, _nowe.json). Niepowodzenie zapisuje porazke:
    relay nie da temu wykonawcy tej paczki ponownie przez 2 h, tylko kolejnemu w kolejnosci.
    Kody: 0 wykonano (albo odmowa zapisana jako wynik), 1 wykonawca nie powiodl sie, 2 zle wywolanie."""
    import wiadra
    korzen_p = _korzen(korzen)
    pasy_sc = Path(pasy_plik or korzen_p / "_narzedzia" / "pasy.json")
    try:
        cfg_wyk = wczytaj_konfiguracje(korzen=korzen_p)
        # zwykle relay juz zarezerwowal miejsce (wiadra.wybierz) i tylko przepisujemy PID; nowa rezerwacja
        # (relay przerwany przed przepisaniem) liczy sie ostroznie jako praca lokalna
        wiadra.przepisz_rezerwacje(korzen_p, agent, id_, os.getpid(), wykonawca=nazwa, lokalna=True)
    except Exception as e:                      # noqa: BLE001 - bez rezerwacji relay sprobuje w nastepnym biegu
        _loguj_wykonawce(korzen_p, agent, f"{id_}: relay -> {nazwa}: start nieudany: {type(e).__name__}: {e}")
        return 2
    try:
        try:
            cfg = eksport.wczytaj_config(pasy_sc)
        except (OSError, ValueError) as e:
            _loguj_wykonawce(korzen_p, agent, f"{id_}: relay -> {nazwa}: nie wczytano {pasy_sc}: {e}")
            return 2
        pas = (cfg.get("pasy") or {}).get(agent)
        if not isinstance(pas, dict):
            _loguj_wykonawce(korzen_p, agent, f"{id_}: relay -> {nazwa}: brak pasa {agent} w {pasy_sc}")
            return 2
        if pauza.aktywna(korzen=korzen_p):
            _loguj_wykonawce(korzen_p, agent, f"{id_}: relay -> {nazwa}: aktywna pauza; paczka wraca do kolejki")
            return 1
        if nazwa == "subskrypcja" or czy_terminal({"repo": bool(pas.get("zrodlo"))}, cfg_wyk.get("api") or {}):
            pomiar = wiadra.czekaj_na_chlodzenie(korzen_p, wiadra.konfiguracja(cfg_wyk),
                                                 f"{agent} {id_} ({nazwa}, relay)")
        else:
            pomiar = wiadra.odczytaj_termike(korzen_p)
        _loguj_wykonawce(korzen_p, agent, f"{id_}: relay -> {nazwa} (powod: {POWOD_RELAYA})")
        if nazwa == "subskrypcja":
            ok, blad = wykonaj_subskrypcja(agent, id_, pas, pasy_sc, powod=POWOD_RELAYA, timeout_min=timeout_min,
                                           cfg_wyk=cfg_wyk, korzen=korzen_p, pomiar=pomiar, dostarcz=False)
        else:
            ok, blad = wykonaj_api(agent, id_, pas, pasy_sc, powod=POWOD_RELAYA, timeout_min=timeout_min,
                                   cfg_wyk=cfg_wyk, korzen=korzen_p, pomiar=pomiar, dostarcz=False)
        if ok:
            _loguj_wykonawce(korzen_p, agent, f"{id_}: {nazwa} zakonczyl paczke (wynik zglosi odbior.py)")
            return 0
        if blad != BLAD_BLOKADY:              # zajeta blokada pasa: chwilowe, relay sprobuje ponownie
            wiadra.zapisz_porazke(korzen_p, agent, id_, nazwa)
        _loguj_wykonawce(korzen_p, agent, f"{id_}: {nazwa} nie powiodl sie: {blad}; paczka wraca do kolejki")
        return 1
    finally:
        wiadra.zwolnij_rezerwacje(korzen_p, agent, id_)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Wykonanie paczki przez wykonawce lokalnego (uruchamia relay)")
    ap.add_argument("--wykonaj", nargs=2, metavar=("PAS", "ID"), required=True)
    ap.add_argument("--wykonawca", choices=["subskrypcja", "api"], required=True)
    ap.add_argument("--korzen", help="korzen kolejki (domyslnie czekaj.KORZEN)")
    ap.add_argument("--pasy", help="pasy.json (domyslnie <korzen>/_narzedzia/pasy.json)")
    ap.add_argument("--timeout-min", type=float, default=240)
    a = ap.parse_args(argv)
    agent, id_ = a.wykonaj
    if not re.fullmatch(r"agent_\d{4}", agent) or not relay.RE_ID.fullmatch(id_):
        eksport.wypisz("uzycie: wykonawcy.py --wykonaj agent_00NN <ID> --wykonawca subskrypcja|api")
        return 2
    global KORZEN
    if a.korzen:
        KORZEN = Path(a.korzen)
        czekaj.KORZEN = relay.KORZEN = KORZEN    # logi i sciezki pomocnicze w tym samym korzeniu
    return wykonaj_odlaczony(agent, id_, a.wykonawca, korzen=KORZEN, pasy_plik=a.pasy, timeout_min=a.timeout_min)


if __name__ == "__main__":
    sys.exit(main())
