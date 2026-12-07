"""Stan okien tygodniowych pul Antigravity i automatyczne dotykanie (ping) po resecie.

Pliki w <KORZEN>/_logi/:
- okna_pul.json — stan okien osobno dla puli `claude` i `gemini`
  (reset_znany, pierwsze_uzycie, reset_spodziewany, ping, ostatnie_uzycie);
- pingi.log     — log JSON na wiersz (czas, pula, model, powod, rozmowa, pas);
- ping_pul.lock — blokada przed podwojnym wyzwoleniem pingu przez rownolegle biegi;
- okna_pul.lock — krotka blokada atomowego zapisu okna_pul.json dla wspolbieznych pasow;
- ostatni_start.json / ostatni_start.lock — wspolny znacznik ostatniego startu rozmowy (rozmowa paczki albo ping)
  i krotka blokada jego zapisu (odstep miedzy startami, patrz zarezerwuj_start).
"""
import json
import math
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import eksport

PULE = ("claude", "gemini")
DOMYSLNY_PAS_PING = "agent_0001"
DOMYSLNY_MODEL_PULI = {
    "claude": "claude-sonnet-5-5-high",
    "gemini": "gemini-4-neon-high",
}
OKNO_TYDZIEN_S = 7 * 24 * 3600
PING_BEZCZYNNOSC_S = 12 * 3600
PING_PROMPT = "Odpowiedz jednym slowem: ok"
PING_BLOKADA_MAX_S = 10 * 60
STAN_BLOKADA_MAX_S = 60
STAN_BLOKADA_CZEKAJ_S = 3.0
ODSTEP_STARTOW_S = 45          # najmniejszy odstep miedzy wyzwoleniami rozmow (z dowolnego pasa)
ODSTEP_BLOKADA_MAX_S = 60
ODSTEP_BLOKADA_CZEKAJ_S = 3.0
GRANICA_5H_DOMYSLNA_S = 5 * 3600
RE_CONV_ID = re.compile(r'"conversationId"\s*:\s*"([0-9a-fA-F-]{36})"')


def pula_modelu(model):
    """Pula modelu w Antigravity: 'claude' dla modeli claude-*, w przeciwnym razie 'gemini'."""
    return "claude" if str(model or "").lower().startswith("claude-") else "gemini"


def _czas_na_ts(wartosc):
    """Znacznik ISO (lokalny albo ze strefa/Z) -> timestamp (float) albo None."""
    if not wartosc or not isinstance(wartosc, str):
        return None
    try:
        s = wartosc.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, OSError):
        return None


def _ts_na_iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def pas_pingu(cfg):
    """Zwraca nazwe pasa wskazanego kluczem ping_pul w pasy.json (domyslnie agent_0001); None = wylaczone."""
    if not isinstance(cfg, dict):
        return DOMYSLNY_PAS_PING
    if "ping_pul" not in cfg or cfg["ping_pul"] is None:
        return DOMYSLNY_PAS_PING
    wart = cfg["ping_pul"]
    if wart is False:
        return None
    if wart is True:
        return DOMYSLNY_PAS_PING
    if isinstance(wart, str):
        s = wart.strip()
        return s or None
    return None


def plik_okien(korzen):
    return Path(korzen) / "_logi" / "okna_pul.json"


def plik_pingow(korzen):
    return Path(korzen) / "_logi" / "pingi.log"


def plik_blokady_pingu(korzen):
    return Path(korzen) / "_logi" / "ping_pul.lock"


def plik_blokady_stanu(korzen):
    return Path(korzen) / "_logi" / "okna_pul.lock"


def plik_ostatniego_startu(korzen):
    return Path(korzen) / "_logi" / "ostatni_start.json"


def plik_blokady_startu(korzen):
    return Path(korzen) / "_logi" / "ostatni_start.lock"


def _pusty_wpis():
    return {
        "reset_znany": None,
        "pierwsze_uzycie": None,
        "reset_spodziewany": None,
        "ping": None,
        "ostatnie_uzycie": None,
    }


def _normalizuj_okna(dane):
    wynik = {}
    zrodlo = dane if isinstance(dane, dict) else {}
    for pula in PULE:
        wpis = _pusty_wpis()
        stary = zrodlo.get(pula)
        if isinstance(stary, dict):
            for k in wpis:
                if k in stary:
                    wpis[k] = stary[k]
        wynik[pula] = wpis
    return wynik


def wczytaj_okna(korzen):
    """Wczytuje <korzen>/_logi/okna_pul.json; brak albo blad daje pusty stan dla claude i gemini."""
    try:
        dane = json.loads(plik_okien(korzen).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        dane = {}
    return _normalizuj_okna(dane)


def zapisz_okna(korzen, okna, agent=None, log_fn=None):
    """Zapis atomowy <korzen>/_logi/okna_pul.json; blad zapisu nie zatrzymuje kolejki."""
    try:
        plik = plik_okien(korzen)
        plik.parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik, _normalizuj_okna(okna))
        return True
    except OSError as e:
        if log_fn and agent:
            log_fn(agent, f"nie zapisano okna_pul.json: {e}")
        return False


def _wczytaj_pule(korzen):
    try:
        dane = json.loads((Path(korzen) / "_logi" / "pule.json").read_text(encoding="utf-8-sig"))
        return dane if isinstance(dane, dict) else {}
    except (OSError, ValueError):
        return {}


def _zajmij_blokade(plik, max_s, czekaj_s=0.0):
    """Atomowa blokada plikowa z unikalnym tokenem (proces + watek + czas). Zwraca token albo None."""
    plik = Path(plik)
    try:
        plik.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    token = f"{os.getpid()}:{threading.get_ident()}:{time.time_ns()}"
    koniec = time.monotonic() + max(0.0, float(czekaj_s))
    while True:
        try:
            fd = os.open(plik, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - plik.stat().st_mtime >= max_s:
                    plik.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() >= koniec:
                return None
            time.sleep(0.05)
            continue
        except OSError:
            return None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
        except OSError:
            return None
        return token


def _zwolnij_blokade(plik, token):
    if not token:
        return
    try:
        plik = Path(plik)
        if plik.read_text(encoding="utf-8").strip() == token:
            plik.unlink()
    except OSError:
        pass


def zajmij_blokade_pingu(korzen):
    return _zajmij_blokade(plik_blokady_pingu(korzen), PING_BLOKADA_MAX_S, czekaj_s=0.0)


def zwolnij_blokade_pingu(korzen, token):
    _zwolnij_blokade(plik_blokady_pingu(korzen), token)


def _ostatni_start_ts(korzen):
    """Czas ostatniego startu z ostatni_start.json (float) albo None (brak pliku, zly format)."""
    try:
        dane = json.loads(plik_ostatniego_startu(korzen).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    ts = dane.get("ts") if isinstance(dane, dict) else None
    return float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None


def _pozostalo_s(ostatni_ts, teraz, odstep):
    """Ile pelnych sekund (w gore) brakuje do konca odstepu; 0 = wolno startowac. Znacznik z przyszlosci
    (cofniety zegar) nie wstrzymuje startow dluzej niz jeden odstep."""
    if ostatni_ts is None:
        return 0
    return max(0, min(odstep, math.ceil(ostatni_ts + odstep - teraz)))


def pozostalo_do_startu(korzen, teraz=None, odstep=None):
    """Tylko odczyt (dry-run): ile sekund zostalo do konca odstepu po ostatnim starcie; 0 = wolno."""
    teraz = time.time() if teraz is None else float(teraz)
    odstep = ODSTEP_STARTOW_S if odstep is None else odstep
    return _pozostalo_s(_ostatni_start_ts(korzen), teraz, odstep)


def zarezerwuj_start(korzen, teraz=None, odstep=None, agent=None):
    """Rezerwuje start rozmowy (paczki albo pingu) pod wspolna blokada: 0 = odstep minal, znacznik w
    _logi/ostatni_start.json odswiezony, wolno startowac; N > 0 = jeszcze N s, nie startuj (paczka zostaje
    w kolejce do nastepnego biegu). Relaye pasow biegna rownolegle, wiec odczyt i zapis znacznika sa niepodzielne.
    Brak mozliwosci utworzenia folderu _logi nie zatrzymuje kolejki (0); zajeta blokada daje 1 (ponowna proba
    w nastepnym biegu; martwa blokada jest przejmowana po ODSTEP_BLOKADA_MAX_S)."""
    teraz = time.time() if teraz is None else float(teraz)
    odstep = ODSTEP_STARTOW_S if odstep is None else odstep
    try:
        plik_ostatniego_startu(korzen).parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0
    token = _zajmij_blokade(plik_blokady_startu(korzen), ODSTEP_BLOKADA_MAX_S, czekaj_s=ODSTEP_BLOKADA_CZEKAJ_S)
    if token is None:
        return 1
    try:
        pozostalo = _pozostalo_s(_ostatni_start_ts(korzen), teraz, odstep)
        if pozostalo > 0:
            return pozostalo
        try:
            eksport.zapisz_json(plik_ostatniego_startu(korzen), {"ts": teraz, "czas": _ts_na_iso(teraz), "pas": agent})
        except OSError:
            pass
        return 0
    finally:
        _zwolnij_blokade(plik_blokady_startu(korzen), token)


def _jest_wyczerpana(pule, pula, teraz):
    wpis = pule.get(pula) if isinstance(pule, dict) else None
    if not isinstance(wpis, dict):
        return None
    do_ts = _czas_na_ts(wpis.get("do"))
    if do_ts is not None and teraz < do_ts:
        return wpis
    return None


def _reset_tygodniowy_z_pule(pule, pula, teraz):
    """Zwraca (do_iso, do_ts), gdy w pule.json minal limit tygodniowy puli; inaczej (None, None)."""
    wpis = pule.get(pula) if isinstance(pule, dict) else None
    if not isinstance(wpis, dict):
        return None, None
    rodzaj = str(wpis.get("rodzaj") or "").strip().lower()
    if rodzaj in ("5h", "nieznany"):
        return None, None
    do_iso = wpis.get("do")
    do_ts = _czas_na_ts(do_iso)
    if do_ts is None or teraz < do_ts:
        return None, None
    return do_iso, do_ts


def _synchronizuj_reset_znany(wpis_okna, pule, pula, teraz):
    """Aktualizuje reset_znany z pule.json, gdy minal nowszy limit tygodniowy."""
    do_iso, do_ts = _reset_tygodniowy_z_pule(pule, pula, teraz)
    if do_ts is None:
        return False
    stary_ts = _czas_na_ts(wpis_okna.get("reset_znany"))
    if stary_ts is None or do_ts > stary_ts:
        wpis_okna["reset_znany"] = do_iso
        return True
    return False


def _czy_nowe_okno(wpis_okna, teraz):
    """True, gdy uzycie w chwili teraz otwiera nowe okno tygodniowe (ustawia pierwsze_uzycie)."""
    pierwsze_ts = _czas_na_ts(wpis_okna.get("pierwsze_uzycie"))
    if pierwsze_ts is None:
        return True
    reset_znany_ts = _czas_na_ts(wpis_okna.get("reset_znany"))
    if reset_znany_ts is not None and reset_znany_ts <= teraz and pierwsze_ts < reset_znany_ts:
        return True
    reset_spodz_ts = _czas_na_ts(wpis_okna.get("reset_spodziewany"))
    if reset_spodz_ts is None:
        reset_spodz_ts = pierwsze_ts + OKNO_TYDZIEN_S
    if teraz >= reset_spodz_ts:
        return True
    return False


def _zastosuj_uzycie(wpis_okna, teraz, czy_ping=False):
    """Aktualizuje wpis okna dla wyzwolonej rozmowy albo pingu."""
    teraz_iso = _ts_na_iso(teraz)
    if _czy_nowe_okno(wpis_okna, teraz):
        wpis_okna["pierwsze_uzycie"] = teraz_iso
        wpis_okna["reset_spodziewany"] = _ts_na_iso(teraz + OKNO_TYDZIEN_S)
    stare_ost = _czas_na_ts(wpis_okna.get("ostatnie_uzycie"))
    if stare_ost is None or teraz >= stare_ost:
        wpis_okna["ostatnie_uzycie"] = teraz_iso
    if czy_ping:
        wpis_okna["ping"] = teraz_iso


def uzycia_z_logow(korzen, pula):
    """Lista (ts_start, ts_koniec) rozmow Antigravity danej puli ze wszystkich _logi/pula_*.log."""
    logi_dir = Path(korzen) / "_logi"
    if not logi_dir.is_dir():
        return []
    wynik = []
    for plik in sorted(logi_dir.glob("pula_*.log")):
        try:
            linie = plik.read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        for linia in linie:
            linia = linia.strip()
            if not linia:
                continue
            try:
                wpis = json.loads(linia)
            except ValueError:
                continue
            if not isinstance(wpis, dict):
                continue
            wyk = str(wpis.get("wykonawca") or "antigravity").strip().lower()
            if wyk != "antigravity" or wpis.get("limit"):
                continue
            if pula_modelu(wpis.get("model")) != pula:
                continue
            start_raw = wpis.get("start")
            ts_start = float(start_raw) if isinstance(start_raw, (int, float)) else None
            ts_czas = _czas_na_ts(wpis.get("czas"))
            if ts_start is None and ts_czas is None:
                continue
            if ts_start is None:
                ts_start = ts_czas
            if ts_czas is None:
                ts_czas = ts_start
            wynik.append((ts_start, max(ts_start, ts_czas)))
    wynik.sort()
    return wynik


def _uzupelnij_pierwsze_z_logow(wpis, log_uzycia, granica_ts, teraz):
    """Jesli w pula_*.log byla rozmowa Antigravity po granica_ts, uzupelnia pierwsze_uzycie."""
    for ts_start, ts_koniec in log_uzycia:
        if granica_ts <= ts_start <= teraz:
            wpis["pierwsze_uzycie"] = _ts_na_iso(ts_start)
            wpis["reset_spodziewany"] = _ts_na_iso(ts_start + OKNO_TYDZIEN_S)
            stare_ost = _czas_na_ts(wpis.get("ostatnie_uzycie"))
            if stare_ost is None or ts_koniec > stare_ost:
                wpis["ostatnie_uzycie"] = _ts_na_iso(ts_koniec)
            return True
    return False


def _ostatnia_aktywnosc_ts(wpis, log_uzycia, pule, pula):
    """Najnowszy znany znacznik aktywnosci puli w Antigravity (okna_pul, pula_*.log, pule.json)."""
    kandydaci = []
    for klucz in ("ostatnie_uzycie", "pierwsze_uzycie", "ping"):
        ts = _czas_na_ts(wpis.get(klucz))
        if ts is not None:
            kandydaci.append(ts)
    if log_uzycia:
        kandydaci.append(max(ts_koniec for _, ts_koniec in log_uzycia))
    wpis_puli = pule.get(pula) if isinstance(pule, dict) else None
    if isinstance(wpis_puli, dict):
        wycz_ts = _czas_na_ts(wpis_puli.get("wyczerpana"))
        if wycz_ts is not None:
            kandydaci.append(wycz_ts)
        elif str(wpis_puli.get("rodzaj") or "").strip().lower() == "5h":
            do_ts = _czas_na_ts(wpis_puli.get("do"))
            if do_ts is not None:
                kandydaci.append(do_ts - GRANICA_5H_DOMYSLNA_S)
    return max(kandydaci) if kandydaci else None


def decyzja_pingu(korzen, pula, okna_wpis, pule, teraz):
    """Ocenia, czy pula wymaga pingu. Zwraca (powod, szczegoly, nowy_wpis, zmieniono_stan).

    Powody:
    - 'reset_znany'       — minal czas `do` limitu tygodniowego z pule.json i brak uzycia po nim;
    - 'reset_spodziewany' — minal czas `pierwsze_uzycie` + 7 dni i brak uzycia po nim;
    - 'bezcynnosc'        — pula nie jest wyczerpana, a od >= 12 h nie bylo na niej zadnej rozmowy;
    - None                — ping niepotrzebny.
    """
    wpis = dict(okna_wpis)
    zmieniono = False

    if _jest_wyczerpana(pule, pula, teraz):
        return None, None, wpis, False

    if _synchronizuj_reset_znany(wpis, pule, pula, teraz):
        zmieniono = True

    log_uzycia = uzycia_z_logow(korzen, pula)

    reset_znany_ts = _czas_na_ts(wpis.get("reset_znany"))
    pierwsze_ts = _czas_na_ts(wpis.get("pierwsze_uzycie"))
    if reset_znany_ts is not None and reset_znany_ts <= teraz:
        if pierwsze_ts is None or pierwsze_ts < reset_znany_ts:
            if _uzupelnij_pierwsze_z_logow(wpis, log_uzycia, reset_znany_ts, teraz):
                zmieniono = True

    pierwsze_ts = _czas_na_ts(wpis.get("pierwsze_uzycie"))
    reset_spodz_ts = _czas_na_ts(wpis.get("reset_spodziewany"))
    if reset_spodz_ts is None and pierwsze_ts is not None:
        reset_spodz_ts = pierwsze_ts + OKNO_TYDZIEN_S
    if reset_spodz_ts is not None and reset_spodz_ts <= teraz:
        if _uzupelnij_pierwsze_z_logow(wpis, log_uzycia, reset_spodz_ts, teraz):
            zmieniono = True

    pierwsze_ts = _czas_na_ts(wpis.get("pierwsze_uzycie"))
    ping_ts = _czas_na_ts(wpis.get("ping"))
    reset_spodz_ts = _czas_na_ts(wpis.get("reset_spodziewany"))
    if reset_spodz_ts is None and pierwsze_ts is not None:
        reset_spodz_ts = pierwsze_ts + OKNO_TYDZIEN_S

    # 1. Po znanym resecie (do z pule.json dla limitu tygodniowego)
    if reset_znany_ts is not None and reset_znany_ts <= teraz:
        uzyto_po = (
            (pierwsze_ts is not None and pierwsze_ts >= reset_znany_ts)
            or (ping_ts is not None and ping_ts >= reset_znany_ts)
        )
        if not uzyto_po:
            return "reset_znany", wpis["reset_znany"], wpis, zmieniono

    # 2. Po spodziewanym resecie (pierwsze_uzycie + 7 dni)
    if reset_spodz_ts is not None and reset_spodz_ts <= teraz:
        uzyto_po = (
            (pierwsze_ts is not None and pierwsze_ts >= reset_spodz_ts)
            or (ping_ts is not None and ping_ts >= reset_spodz_ts)
        )
        if not uzyto_po:
            szczegoly = wpis.get("reset_spodziewany") or _ts_na_iso(reset_spodz_ts)
            return "reset_spodziewany", szczegoly, wpis, zmieniono

    # 3. Podtrzymanie (reset poza harmonogramem): brak rozmowy od >= PING_BEZCZYNNOSC_S
    ostatnia_ts = _ostatnia_aktywnosc_ts(wpis, log_uzycia, pule, pula)
    if ostatnia_ts is None:
        return "bezcynnosc", "brak wczesniejszych rozmow", wpis, zmieniono
    bezcz_s = teraz - ostatnia_ts
    if bezcz_s >= PING_BEZCZYNNOSC_S:
        godz = int(bezcz_s // 3600)
        return "bezcynnosc", f"{godz} h od {_ts_na_iso(ostatnia_ts)}", wpis, zmieniono

    return None, None, wpis, zmieniono


def zarejestruj_uzycie(korzen, pula_lub_model, teraz=None, pule=None, agent=None, log_fn=None):
    """Zapisuje uzycie puli po wyzwoleniu prawdziwej rozmowy (uzupelnia pierwsze_uzycie i ostatnie_uzycie)."""
    pula = pula_lub_model if pula_lub_model in PULE else pula_modelu(pula_lub_model)
    teraz = time.time() if teraz is None else float(teraz)
    token = _zajmij_blokade(plik_blokady_stanu(korzen), STAN_BLOKADA_MAX_S, czekaj_s=STAN_BLOKADA_CZEKAJ_S)
    try:
        okna = wczytaj_okna(korzen)
        pule_dane = pule if isinstance(pule, dict) else _wczytaj_pule(korzen)
        _synchronizuj_reset_znany(okna[pula], pule_dane, pula, teraz)
        _zastosuj_uzycie(okna[pula], teraz, czy_ping=False)
        zapisz_okna(korzen, okna, agent=agent, log_fn=log_fn)
        return okna[pula]
    finally:
        _zwolnij_blokade(plik_blokady_stanu(korzen), token)


def _zapisz_wpis_puli(korzen, pula, aktualizator, agent=None, log_fn=None):
    """Atomowo wczytuje okna_pul.json, aktualizuje jedna pule i zapisuje pod krotka blokada."""
    token = _zajmij_blokade(plik_blokady_stanu(korzen), STAN_BLOKADA_MAX_S, czekaj_s=STAN_BLOKADA_CZEKAJ_S)
    try:
        okna = wczytaj_okna(korzen)
        aktualizator(okna[pula])
        zapisz_okna(korzen, okna, agent=agent, log_fn=log_fn)
        return okna[pula]
    finally:
        _zwolnij_blokade(plik_blokady_stanu(korzen), token)


def _dopisz_log_pingu(korzen, wpis, agent=None, log_fn=None):
    try:
        plik = plik_pingow(korzen)
        plik.parent.mkdir(parents=True, exist_ok=True)
        with open(plik, "a", encoding="utf-8") as f:
            f.write(json.dumps(wpis, ensure_ascii=False) + "\n")
        return True
    except OSError as e:
        if log_fn and agent:
            log_fn(agent, f"nie zapisano pingi.log: {e}")
        return False


def _opis_powodu_log(powod, szczegoly):
    if powod == "reset_znany":
        return f"po resecie ({szczegoly})"
    if powod == "reset_spodziewany":
        return f"po resecie spodziewanym ({szczegoly})"
    return f"po bezczynnosci ({szczegoly})"


def sprawdz_i_pinguj(korzen, agent, pasy_sciezka, exe, uruchom_rozmowe_fn, log_fn, dry_run=False, teraz=None):
    """Sprawdza obie pule (claude, gemini) i wyzwala pingi, jesli ten pas jest pasem ping_pul.

    Zwraca liste slownikow wykonanych (albo zaplanowanych w dry-run) pingow.
    """
    try:
        cfg = eksport.wczytaj_config(pasy_sciezka)
    except (OSError, ValueError):
        return []
    if pas_pingu(cfg) != agent:
        return []

    teraz = time.time() if teraz is None else float(teraz)
    token = None
    if not dry_run:
        token = zajmij_blokade_pingu(korzen)
        if token is None:
            return []

    wyniki = []
    try:
        for pula in PULE:
            pule = _wczytaj_pule(korzen)
            okna = wczytaj_okna(korzen)
            powod, szczegoly, wpis, zmieniono = decyzja_pingu(korzen, pula, okna[pula], pule, teraz)
            if powod is None:
                if zmieniono and not dry_run:
                    _zapisz_wpis_puli(korzen, pula, lambda w, src=wpis: w.update(src), agent=agent, log_fn=log_fn)
                continue

            model = DOMYSLNY_MODEL_PULI[pula]
            opis_powodu = _opis_powodu_log(powod, szczegoly)
            if dry_run:
                log_fn(agent, f"[dry-run] ping puli {pula} {opis_powodu} (model {model})")
                wyniki.append({"pula": pula, "model": model, "powod": powod, "dry_run": True})
                continue

            if not exe:
                log_fn(agent, f"ping puli {pula} pominiety: brak agentapi w PATH")
                continue

            # ping to tez start rozmowy: odstep jak przy paczkach (wspolny znacznik); ping ponowi sie w kolejnym biegu
            pozostalo = zarezerwuj_start(korzen, agent=agent)
            if pozostalo > 0:
                log_fn(agent, f"ping puli {pula} czeka: odstep startow (jeszcze {pozostalo} s)")
                continue

            try:
                kod, wyjscie, bledy = uruchom_rozmowe_fn(exe, model, f"ping puli {pula}", PING_PROMPT)
            except Exception as e:
                log_fn(agent, f"ping puli {pula} nieudany ({type(e).__name__}: {e})")
                continue

            if kod != 0:
                log_fn(agent, f"ping puli {pula} nieudany (agentapi kod {kod}): {(bledy or wyjscie).strip()[:300]}")
                continue

            m = RE_CONV_ID.search(wyjscie or "")
            conv = m.group(1) if m else f"ping-{pula}-{int(teraz)}"

            def _aktualizuj_po_pingu(w, p=pula, pule_d=pule, t=teraz):
                _synchronizuj_reset_znany(w, pule_d, p, t)
                _zastosuj_uzycie(w, t, czy_ping=True)

            _zapisz_wpis_puli(korzen, pula, _aktualizuj_po_pingu, agent=agent, log_fn=log_fn)

            wpis_logu = {
                "czas": _ts_na_iso(teraz),
                "pula": pula,
                "model": model,
                "powod": powod,
                "rozmowa": conv,
                "pas": agent,
            }
            _dopisz_log_pingu(korzen, wpis_logu, agent=agent, log_fn=log_fn)
            log_fn(agent, f"ping puli {pula} {opis_powodu} (model {model}; rozmowa {conv})")
            wyniki.append(wpis_logu)
    finally:
        zwolnij_blokade_pingu(korzen, token)
    return wyniki
