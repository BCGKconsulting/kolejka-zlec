"""Przelacznik wykonawcy subskrypcji w kolejce _gemini_lane (narzedzie opiekuna kolejki).

Uzycie:
  python -I przelacznik.py subskrypcja A|B|off
  python -I przelacznik.py status

Zapisuje _narzedzia\\wykonawcy.json atomowo (sekcja `wiadra` zostaje). `status` pokazuje tez stan wiader
kolejki (wiadra.py). Kody wyjscia: 0 ok, 2 zle wywolanie.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eksport  # noqa: E402
import wiadra  # noqa: E402
import wykonawcy  # noqa: E402

KORZEN = None          # None: wykonawcy._korzen()
WYKONAWCY_PLIK = None  # None: <korzen>/_narzedzia/wykonawcy.json


def _sciezka_cfg(korzen=None, sciezka=None):
    if sciezka is not None:
        return Path(sciezka)
    if WYKONAWCY_PLIK is not None:
        return Path(WYKONAWCY_PLIK)
    return wykonawcy.sciezka_konfiguracji(korzen=korzen if korzen is not None else KORZEN)


def _korzen_roboczy(korzen=None):
    return wykonawcy._korzen(korzen if korzen is not None else KORZEN)


def ustaw_subskrypcje(wartosc, korzen=None, sciezka=None):
    """Ustawia konto subskrypcji (np. 'A', 'B') albo wylacza ('off'). Zapisuje wykonawcy.json atomowo."""
    plik = _sciezka_cfg(korzen=korzen, sciezka=sciezka)
    cfg = wykonawcy.wczytaj_konfiguracje(korzen=korzen if korzen is not None else KORZEN, sciezka=plik)
    cel = str(wartosc or "").strip()
    if not cel:
        raise ValueError("podaj nazwe konta (np. A, B) albo off")
    if cel.lower() == "off":
        cfg["wlaczone"]["subskrypcja"] = False
        cfg["subskrypcja"]["konto"] = None
        plik.parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik, cfg)
        return cfg, None, None

    konto, config_dir = wykonawcy.znajdz_konto_subskrypcji(cfg, konto=cel)
    if not konto or not config_dir:
        dostepne = ", ".join(sorted((cfg.get("subskrypcja") or {}).get("konta") or {})) or "brak"
        raise ValueError(f"nieznane konto subskrypcji: {cel!r} (dostepne: {dostepne}, off)")
    cfg["wlaczone"]["subskrypcja"] = True
    cfg["subskrypcja"]["konto"] = konto
    plik.parent.mkdir(parents=True, exist_ok=True)
    eksport.zapisz_json(plik, cfg)
    return cfg, konto, config_dir


def formatuj_status(korzen=None, sciezka=None, teraz=None):
    """Zwraca czytelny opis: kolejnosc, wlaczniki, konto, stan logowania i blokade limitu."""
    korzen_p = _korzen_roboczy(korzen)
    plik = _sciezka_cfg(korzen=korzen_p, sciezka=sciezka)
    cfg = wykonawcy.wczytaj_konfiguracje(korzen=korzen_p, sciezka=plik)

    kolejnosc = " -> ".join(cfg.get("kolejnosc") or [])
    wl = cfg.get("wlaczone") or {}
    wl_txt = ", ".join(
        f"{k}={'tak' if wl.get(k) else 'nie'}"
        for k in (cfg.get("kolejnosc") or list(wl.keys()))
    )
    sub_cfg = cfg.get("subskrypcja") or {}
    konto_raw = sub_cfg.get("konto")
    konto, config_dir = wykonawcy.znajdz_konto_subskrypcji(cfg)
    wlaczona = bool(wl.get("subskrypcja", False))

    linie = [
        f"kolejnosc: {kolejnosc}",
        f"wlaczone: {wl_txt}",
    ]
    if konto and config_dir:
        stan_wl = "wlaczona" if wlaczona else "wylaczona"
        linie.append(f"subskrypcja: {stan_wl}, konto {konto} ({config_dir})")
        auth = wykonawcy.sprawdz_logowanie_subskrypcji(config_dir)
        if auth.get("ok"):
            det = [f"metoda: {auth.get('metoda')}"]
            if auth.get("email"):
                det.append(f"email: {auth['email']}")
            if auth.get("wygasa"):
                det.append(f"wygasa: {auth['wygasa']}")
            linie.append(f"logowanie ({konto}): ok ({', '.join(det)})")
        else:
            powod = auth.get("powod") or "brak logowania"
            linie.append(f"logowanie ({konto}): brak ({powod})")
        blok = wykonawcy.blokada_subskrypcji(konto, korzen=korzen_p, teraz=teraz)
        if blok:
            reset_txt = blok.get("reset") or "nieznany"
            linie.append(
                f"blokada limitu ({wykonawcy.klucz_blokady_subskrypcji(konto)}): "
                f"aktywna do {blok.get('do') or '?'} (reset: {reset_txt})"
            )
        else:
            linie.append(f"blokada limitu ({wykonawcy.klucz_blokady_subskrypcji(konto)}): brak")
    else:
        stan_wl = "wlaczona (brak poprawnego konta)" if wlaczona else "wylaczona"
        konto_info = f", wpisane konto: {konto_raw!r}" if konto_raw else ""
        linie.append(f"subskrypcja: {stan_wl}, konto: brak{konto_info}")
        linie.append("logowanie: brak wybranego konta")
        aktywne_blokady = []
        for k in sorted((sub_cfg.get("konta") or {}).keys()):
            blok = wykonawcy.blokada_subskrypcji(k, korzen=korzen_p, teraz=teraz)
            if blok:
                aktywne_blokady.append(
                    f"{wykonawcy.klucz_blokady_subskrypcji(k)} do {blok.get('do') or '?'}"
                )
        if aktywne_blokady:
            linie.append("blokada limitu: " + "; ".join(aktywne_blokady))
        else:
            linie.append("blokada limitu: brak")
    try:
        pomiar = wiadra.odczytaj_termike(korzen_p, teraz=teraz)
        linie += ["", "wiadra kolejki:", wiadra.tabela_stanu(
            wiadra.stan_kolejki(korzen_p, cfg, teraz=teraz, pomiar=pomiar))]
    except Exception as e:      # stan wiader jest dodatkiem: blad nie psuje statusu przelacznika
        linie.append(f"wiadra kolejki: blad odczytu ({type(e).__name__}: {e})")
    return "\n".join(linie)


def _zbuduj_parser():
    ap = argparse.ArgumentParser(description="Przelacznik wykonawcy subskrypcji kolejki _gemini_lane")
    ap.add_argument("--korzen", default=None, help="folder glowny kolejki (domyslnie z konfiguracji)")
    sub = ap.add_subparsers(dest="akcja", required=True)
    p_sub = sub.add_parser("subskrypcja", help="wlacza konto subskrypcji (A|B) albo wylacza (off)")
    p_sub.add_argument("wartosc", help="nazwa konta (np. A, B) albo off")
    sub.add_parser("status", help="pokazuje kolejnosc, wlaczniki, konto, stan logowania i blokade limitu")
    return ap


def main(argv=None, teraz=None):
    ap = _zbuduj_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 2

    korzen = Path(args.korzen) if args.korzen else None
    if args.akcja == "subskrypcja":
        try:
            _cfg, konto, config_dir = ustaw_subskrypcje(args.wartosc, korzen=korzen)
        except ValueError as e:
            eksport.wypisz(f"blad: {e}")
            return 2
        if konto:
            eksport.wypisz(f"subskrypcja: wlaczona, konto {konto} ({config_dir})")
        else:
            eksport.wypisz("subskrypcja: wylaczona (konto: brak)")
        return 0

    if args.akcja == "status":
        eksport.wypisz(formatuj_status(korzen=korzen, teraz=teraz))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
