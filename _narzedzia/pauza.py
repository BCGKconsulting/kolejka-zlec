"""Pauza ciezkiej pracy kolejki _gemini_lane (np. na czas wdrozen innych aplikacji na tym komputerze).

Biblioteka i polecenie CLI:
  python -I pauza.py start --kto agent_0002 --powod "wdrozenie aplikacji" [--max-min 120]
  python -I pauza.py stop
  python -I pauza.py stan

Plik stanu: <KORZEN>\\_logi\\pauza_ciezkiej_pracy.json
Kody wyjscia: 0 ok, 2 zle wywolanie.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# -I wylacza katalog skryptu ze sciezki importu, a potrzebujemy eksport.py
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ustawienia  # noqa: E402
import eksport  # noqa: E402

KORZEN = ustawienia.KORZEN
PLIK_NAZWA = "pauza_ciezkiej_pracy.json"
DOMYSLNY_MAX_MIN = 120
MIN_MAX_MIN = 1
MAX_MAX_MIN = 480
USZKODZONY_MAX_S = 120 * 60


def plik_pauzy(korzen=None):
    """Sciezka do pliku stanu pauzy."""
    return Path(KORZEN if korzen is None else korzen) / "_logi" / PLIK_NAZWA


def _teraz_dt(teraz=None):
    if teraz is None:
        return datetime.now()
    if isinstance(teraz, datetime):
        return teraz
    return datetime.fromtimestamp(float(teraz))


def _teraz_ts(teraz=None):
    if teraz is None:
        return time.time()
    if isinstance(teraz, datetime):
        return teraz.timestamp()
    return float(teraz)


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


def aktywna(teraz=None, korzen=None):
    """Zwraca slownik pauzy, gdy plik istnieje i teraz < do.

    Plik uszkodzony (zly JSON albo brak/niepoprawne pole 'do') traktuje jako aktywny,
    dopoki jego mtime jest mlodszy niz 120 min. W kazdym innym przypadku zwraca None.
    Zaden blad odczytu nie moze zatrzymac kolejki.
    """
    plik = plik_pauzy(korzen)
    try:
        if not plik.is_file():
            return None
        st = plik.stat()
        surowy = plik.read_bytes()
    except OSError:
        return None

    teraz_ts = _teraz_ts(teraz)
    try:
        dane = json.loads(surowy.decode("utf-8-sig"))
    except ValueError:
        dane = None

    if isinstance(dane, dict):
        do_ts = _czas_na_ts(dane.get("do"))
        if do_ts is not None:
            return dict(dane) if teraz_ts < do_ts else None

    wiek = teraz_ts - st.st_mtime
    if wiek < USZKODZONY_MAX_S:
        do_awaryjne = datetime.fromtimestamp(st.st_mtime + USZKODZONY_MAX_S).isoformat(timespec="seconds")
        return {
            "kto": "nieznany",
            "powod": "uszkodzony plik pauzy",
            "od": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "do": do_awaryjne,
            "uszkodzony": True,
        }
    return None


def start(kto, powod, max_min=DOMYSLNY_MAX_MIN, teraz=None, korzen=None):
    """Wlacza albo przedluza pauze ciezkiej pracy (zapis atomowy)."""
    kto_s = str(kto or "").strip()
    powod_s = str(powod or "").strip()
    if not kto_s:
        raise ValueError("wymagane niepuste --kto")
    if not powod_s:
        raise ValueError("wymagane niepuste --powod")
    if isinstance(max_min, bool) or not isinstance(max_min, int) or not (MIN_MAX_MIN <= max_min <= MAX_MAX_MIN):
        raise ValueError(f"--max-min musi byc liczba calkowita z zakresu {MIN_MAX_MIN}-{MAX_MAX_MIN}")

    teraz_dt = _teraz_dt(teraz)
    teraz_ts = teraz_dt.timestamp()
    nowe_do_dt = teraz_dt + timedelta(minutes=max_min)
    nowe_do_ts = nowe_do_dt.timestamp()

    od_iso = teraz_dt.isoformat(timespec="seconds")
    do_iso = nowe_do_dt.isoformat(timespec="seconds")

    plik = plik_pauzy(korzen)
    try:
        if plik.is_file():
            stare = json.loads(plik.read_bytes().decode("utf-8-sig"))
            if isinstance(stare, dict):
                stare_do_ts = _czas_na_ts(stare.get("do"))
                if stare_do_ts is not None and stare_do_ts > teraz_ts:
                    if isinstance(stare.get("od"), str) and stare["od"].strip():
                        od_iso = stare["od"].strip()
                    if stare_do_ts > nowe_do_ts:
                        do_iso = str(stare["do"]).strip()
    except (OSError, ValueError):
        pass

    dane = {"kto": kto_s, "powod": powod_s, "od": od_iso, "do": do_iso}
    plik.parent.mkdir(parents=True, exist_ok=True)
    eksport.zapisz_json(plik, dane)
    return dane


def stop(korzen=None):
    """Wylacza pauze (usuwa plik stanu). Zwraca True, gdy plik istnial."""
    plik = plik_pauzy(korzen)
    try:
        plik.unlink()
        return True
    except FileNotFoundError:
        return False


def formatuj_stan(dane):
    if not dane:
        return "brak aktywnej pauzy"
    kto = dane.get("kto") or "nieznany"
    powod = dane.get("powod") or "-"
    od = dane.get("od") or "?"
    do = dane.get("do") or "?"
    return f"pauza aktywna: {kto} ({powod}) od {od} do {do}"


def _zbuduj_parser():
    ap = argparse.ArgumentParser(description="Pauza ciezkiej pracy kolejki _gemini_lane")
    sub = ap.add_subparsers(dest="akcja", required=True)

    p_start = sub.add_parser("start", help="wlacza albo przedluza pauze")
    p_start.add_argument("--kto", required=True, help="kto wlacza pauze, np. agent_0002")
    p_start.add_argument("--powod", required=True, help="powod pauzy, np. wdrozenie aplikacji")
    p_start.add_argument(
        "--max-min",
        default=str(DOMYSLNY_MAX_MIN),
        help=f"czas trwania w minutach ({MIN_MAX_MIN}-{MAX_MAX_MIN}, domyslnie {DOMYSLNY_MAX_MIN})",
    )

    sub.add_parser("stop", help="wylacza pauze i usuwa plik stanu")
    sub.add_parser("stan", help="wypisuje aktualny stan pauzy")
    return ap


def main(argv=None, teraz=None):
    ap = _zbuduj_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 2

    if args.akcja == "start":
        try:
            max_min = int(args.max_min)
        except ValueError:
            eksport.wypisz(f"zle wywolanie: --max-min musi byc liczba calkowita ({MIN_MAX_MIN}-{MAX_MAX_MIN})")
            return 2
        try:
            dane = start(args.kto, args.powod, max_min=max_min, teraz=teraz)
        except ValueError as e:
            eksport.wypisz(f"zle wywolanie: {e}")
            return 2
        eksport.wypisz(formatuj_stan(dane))
        return 0

    if args.akcja == "stop":
        bylo = stop()
        eksport.wypisz("pauza zatrzymana" if bylo else "brak aktywnej pauzy")
        return 0

    if args.akcja == "stan":
        eksport.wypisz(formatuj_stan(aktywna(teraz=teraz)))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
