"""Automat odbioru wynikow kolejki paczek z kodem (bramka testow i poziom odbioru).

Uzycie:
  pythonw -I odbior_auto.py --config pasy.json --pas agent_00NN [--wynik <folder> [--ponow [--baza <hash>]]]
                            [--dry-run]

Bez --wynik przetwarza wszystkie foldery w <pas>\\output\\*, ktore maja DONE.json,
a nie maja jeszcze AUTO.json (i nie maja swiezego AUTO_trwa).

--ponow (tylko z --wynik): uruchamia bramke jeszcze raz dla gotowego wyniku, takze gdy AUTO.json juz istnieje
(stary AUTO.json i bramka.log trafiaja do <wynik>\\_poprzednie\\<czas>\\) i takze dla statusu `czesciowo`,
jesli wynik ma zmiany.patch.

--baza <hash> (tylko z --ponow): kopia bramki powstaje z repozytorium zrodlowego pasa na commicie <hash>
zamiast na bazie wyniku; AUTO.json dostaje `baza_bramki` (pelny hash) obok `baza`, galaz po zielonej bramce
powstaje na <hash>. Patch, ktory nie wchodzi na <hash>: bramka `blad`, powod
`patch_nie_wchodzi_na_baze:<pliki>` i lista `konflikty`. Nieznany <hash> = kod wyjscia 2.

Polecenia bramki dostaja PATH z katalogami Git (bin, usr\\bin, cmd) przed System32, zeby `bash` byl Git Bashem,
a nie uruchamiaczem WSL. Katalog Git: klucz `git_bash` (w `bramka` pasa albo globalny w pasy.json),
potem `git` z PATH, potem C:\\Program Files\\Git. Bez Git: PATH bez zmian i jedna linia [WARN] w bramka.log wyniku.

Kody wyjscia:
  0 - ok (takze brak paczek, zajeta blokada albo --dry-run)
  1 - blad ogolny
  2 - zla konfiguracja albo brak pasa
"""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

# -I wylacza katalog skryptu ze sciezki importu, a potrzebujemy eksport.py
_TU = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _TU)
if not os.path.isfile(os.path.join(_TU, "eksport.py")) and os.path.isfile(os.path.join(_TU, "narzedzia", "eksport.py")):
    sys.path.insert(0, os.path.join(_TU, "narzedzia"))

import eksport  # noqa: E402
import pauza  # noqa: E402
import wiadra  # noqa: E402
from eksport import (  # noqa: E402
    Dziennik,
    NISKI_PRIORYTET,
    NO_WINDOW,
    git,
    git_ok,
    usun,
    wczytaj_config,
    wewnatrz,
    wypisz,
    zapewnij_moduly,
    zapisz_json,
)

BLOKADA_MAX_S = 90 * 60
ODSWIEZ_BLOKADE_CO_S = 60          # straznik blokady: co ile odswieza czas bramka.lock w trakcie bramki
TRWA_MAX_S = 90 * 60
DOMYSLNIE_POWTORZ_OBLANE = 1       # bramka.powtorz_oblane: ile razy powtorzyc oblane polecenie (0 wylacza)
CZEKAJ_PRZED_POWTORZENIEM_S = 30
DOMYSLNY_TIMEOUT_MIN = 30
DOMYSLNY_LIMIT_LINII = 400
DOMYSLNY_LIMIT_PLIKOW = 15
KALIBRACJA_PACZEK = 3
LIMIT_OPISU_COMMITA = 100
DOMYSLNY_KATALOG_GIT = r"C:\Program Files\Git"
PODKATALOGI_GIT = (("bin",), ("usr", "bin"), ("cmd",))
POWOD_SRODOWISKO = "srodowisko: bash wskazuje na WSL"
LINII_WSL = 10

RE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
RE_SUFIKS_DATY = re.compile(r"_\d{4}-\d{2}-\d{2}(?:.*)?$")
RE_RYZYKO_KRYTYCZNE = re.compile(
    r"^[ \t]*[-*]?[ \t]*\*\*Ryzyko(?::\*\*|\*\*:)[ \t]*`?krytyczne\b",
    re.M | re.I,
)
ZAKAZANE_NAZWY = {"package.json", "package-lock.json", "npm-shrinkwrap.json", "lockfile"}
ZAKAZANE_SLOWA = ("deploy", "install", "setup")


def czas_iso():
    return datetime.now().isoformat(timespec="seconds")


def pusty_patch_info(zakres_nieczytelny=False):
    return {
        "plikow": 0,
        "dodane": 0,
        "usuniete": 0,
        "poza_zakresem": [],
        "zakazane": [],
        "zakres_nieczytelny": bool(zakres_nieczytelny),
    }


# --- blokada i znacznik pracy ---

def blokada_zajeta(plik, zegar=time.time):
    """True gdy istnieje swieza blokada (< 90 min)."""
    try:
        return zegar() - Path(plik).stat().st_mtime < BLOKADA_MAX_S
    except OSError:
        return False


def zajmij_blokade(plik, log, zegar=time.time):
    plik = Path(plik)
    plik.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(plik, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                wiek = zegar() - plik.stat().st_mtime
            except FileNotFoundError:
                continue
            if wiek < BLOKADA_MAX_S:
                return False
            log(f"martwa blokada bramki ({int(wiek)} s), przejmuje", "WARN")
            try:
                plik.unlink()
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        odswiez_blokade(plik, zegar())      # czas blokady wedlug zegara bramki (testy: zegar symulowany)
        return True
    return False


def odswiez_blokade(plik, teraz=None):
    """Ustawia czas blokady na `teraz`, tylko gdy blokada nalezy do tego procesu. Zwraca True po odswiezeniu."""
    plik = Path(plik)
    try:
        if plik.read_text(encoding="utf-8").strip() != str(os.getpid()):
            return False
        if teraz is None:
            os.utime(plik)
        else:
            os.utime(plik, (float(teraz), float(teraz)))
        return True
    except OSError:
        return False


class StraznikBlokady:
    """Watek, ktory co ODSWIEZ_BLOKADE_CO_S odswieza czas bramka.lock, dopoki proces trzyma blokade.
    Dzieki temu blokada nie wygasa (90 min) w trakcie dlugiej bramki: czekanie na miejsce i bezpiecznik
    (do 80 min), kilka wynikow po kolei, powtorzenia oblanych polecen."""

    def __init__(self, plik, co_s=None, zegar=time.time):
        self.plik = Path(plik)
        self.co_s = float(ODSWIEZ_BLOKADE_CO_S if co_s is None else co_s)
        self.zegar = zegar
        self._stop = threading.Event()
        self._watek = None

    def odswiez(self):
        return odswiez_blokade(self.plik, self.zegar())

    def _petla(self):
        while not self._stop.wait(self.co_s):
            self.odswiez()

    def __enter__(self):
        self._watek = threading.Thread(target=self._petla, name="straznik_blokady", daemon=True)
        self._watek.start()
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        if self._watek is not None:
            self._watek.join(timeout=5)
        return False


def zwolnij_blokade(plik):
    plik = Path(plik)
    try:
        if plik.read_text(encoding="utf-8").strip() == str(os.getpid()):
            plik.unlink()
    except OSError:
        pass


def trwa_auto(wynik_dir):
    """True gdy wynik ma znacznik AUTO_trwa mlodszy niz 90 minut."""
    znacznik = Path(wynik_dir) / "AUTO_trwa"
    try:
        return time.time() - znacznik.stat().st_mtime < TRWA_MAX_S
    except OSError:
        return False


# --- odczyt paczki, DONE.json i analiza patcha ---

def wczytaj_json_bezpiecznie(sciezka):
    try:
        with open(sciezka, encoding="utf-8-sig") as f:
            dane = json.load(f)
        return dane if isinstance(dane, dict) else None
    except (OSError, ValueError):
        return None


def id_z_folderu(wynik_dir, done):
    id_ = str((done or {}).get("id") or "").strip()
    if id_:
        return id_
    return RE_SUFIKS_DATY.sub("", Path(wynik_dir).name) or Path(wynik_dir).name


def wczytaj_paczke_md(pas_dir, id_):
    pas_dir = Path(pas_dir)
    for sciezka in (pas_dir / "input" / id_ / "PACZKA.md",
                    pas_dir / "input" / "_archiwum" / id_ / "PACZKA.md"):
        try:
            return sciezka.read_text(encoding="utf-8-sig")
        except OSError:
            continue
    return None


def pole_paczki(tekst, nazwa):
    if not tekst:
        return None
    m = re.search(rf"^[ \t]*[-*]?[ \t]*\*\*{nazwa}(?::\*\*|\*\*:)[ \t]*`?([^\s`]*)", tekst, re.M | re.I)
    if not m:
        return None
    w = m.group(1).rstrip(".,;")
    return w if re.match(r"[A-Za-z0-9]", w) else None


def typ_paczki(pas_dir, id_, tekst_paczki, ma_zrodlo):
    baza_json = wczytaj_json_bezpiecznie(Path(pas_dir) / "prace" / id_ / "BAZA.json")
    if baza_json and baza_json.get("typ"):
        return str(baza_json["typ"]).strip().lower()
    typ = pole_paczki(tekst_paczki, "Typ")
    if typ:
        return typ.lower()
    return "kod" if ma_zrodlo else "dokument"


def _normalizuj_sciezke(sciezka):
    p = str(sciezka).replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def _wyglada_na_sciezke(token, poczatek_punktu=False):
    if not token or token != token.strip():
        return False
    if any(ch in token for ch in (" ", "\t", "(", ")", "{", "}", "[", "]", ";", "=", "//", '"', "'")):
        return False
    if token in (".", "..", "..."):
        return False
    if not poczatek_punktu and not any(ch in token for ch in ("/", "\\", ".")):
        return False
    return True


def dozwolone_prefiksy(tekst_paczki):
    """Lista (prefiks, otwarty) z sekcji '## Zakres zmian' do 'Nie wolno ruszac'; None gdy nieczytelna."""
    if not tekst_paczki:
        return None
    m_start = re.search(r"(?mi)^##[ \t]+Zakres[ \t]+zmian\b.*$", tekst_paczki)
    if not m_start:
        return None
    reszta = tekst_paczki[m_start.end():]
    m_nast = re.search(r"(?m)^##[ \t]+", reszta)
    sekcja = reszta[:m_nast.start()] if m_nast else reszta
    m_stop = re.search(r"(?i)nie[ \t]+wolno[ \t]+rusza[cć]", sekcja)
    if m_stop:
        sekcja = sekcja[:m_stop.start()]
    m_wolno = re.search(r"(?i)wolno[ \t]+zmienia[cć][^\n]*", sekcja)
    if m_wolno:
        sekcja = sekcja[m_wolno.end():]
    prefiksy = []
    for linia in sekcja.splitlines():
        m_pkt = re.match(r"^[ \t]*[-*][ \t]+`([^`\r\n]+)`", linia)
        pierwszy = m_pkt.group(1) if m_pkt else None
        for idx, raw in enumerate(re.findall(r"`([^`\r\n]+)`", linia)):
            poczatek = (idx == 0 and raw == pierwszy)
            if not _wyglada_na_sciezke(raw, poczatek_punktu=poczatek):
                continue
            otwarty = raw.endswith("...")
            bez_kropek = raw[:-3] if otwarty else raw
            norm = _normalizuj_sciezke(bez_kropek)
            if not norm:
                continue
            prefiksy.append((norm, otwarty))
    return prefiksy if prefiksy else None


def w_zakresie(sciezka, prefiksy):
    p = _normalizuj_sciezke(sciezka)
    for pref, otwarty in prefiksy:
        if pref.endswith("/"):
            if p.startswith(pref):
                return True
        elif otwarty:
            if p.startswith(pref):
                return True
        else:
            if p == pref or p.startswith(pref + "/"):
                return True
    return False


def _normalizuj_wzorce(wzorce):
    """Lista niepustych wzorcow glob ze sciezek (ukosniki '/'); zly typ (np. str zamiast listy) = pusta lista."""
    if not wzorce or isinstance(wzorce, (str, bytes, dict)):
        return []
    try:
        elementy = list(wzorce)
    except TypeError:
        return []
    return [norm for w in elementy if isinstance(w, str) and (norm := _normalizuj_sciezke(w))]


def pasuje_do_wzorcow(sciezka, wzorce):
    """True gdy znormalizowana sciezka pasuje do ktoregos wzorca glob (fnmatchcase, `*` obejmuje tez `/`)."""
    p = _normalizuj_sciezke(sciezka)
    if not p:
        return False
    return any(fnmatch.fnmatchcase(p, w) for w in _normalizuj_wzorce(wzorce))


def jest_zakazany(sciezka, wzorce=None):
    p = _normalizuj_sciezke(sciezka)
    pp = PurePosixPath(p)
    nazwa = pp.name.lower()
    czesci = [c.lower() for c in pp.parts]
    if nazwa in ZAKAZANE_NAZWY:
        return True
    if nazwa.endswith((".lock", ".lockb")) or "-lock." in nazwa or ".lock." in nazwa:
        return True
    if nazwa.startswith(".env"):
        return True
    if ".github" in czesci[:-1]:
        return True
    if any(slowo in nazwa for slowo in ZAKAZANE_SLOWA):
        return True
    if fnmatch.fnmatchcase(nazwa, "app.config*.json"):
        return True
    if wzorce and pasuje_do_wzorcow(p, wzorce):
        return True
    return False


def _parsuj_numstat(patch_plik, cwd=None):
    """Parsuje `git apply --numstat -z`. Zwraca (ok, plikow, dodane, usuniete, wszystkie_sciezki)."""
    args = ["-c", "core.quotepath=false"]
    if cwd is not None:
        args += ["-C", str(cwd)]
    args += ["apply", "--numstat", "-z", str(patch_plik)]
    r = git(*args)
    if r.returncode != 0:
        return False, 0, 0, 0, []

    czesci = r.stdout.split("\0")
    i = 0
    plikow = 0
    dodane = 0
    usuniete = 0
    wszystkie_sciezki = []
    while i < len(czesci):
        rek = czesci[i]
        if not rek:
            i += 1
            continue
        pola = rek.split("\t", 2)
        if len(pola) < 3:
            i += 1
            continue
        dod_s, us_s, sciezka = pola
        plikow += 1
        if dod_s.isdigit():
            dodane += int(dod_s)
        if us_s.isdigit():
            usuniete += int(us_s)
        if sciezka == "" and i + 2 < len(czesci):
            # zmiana nazwy albo kopia: \0stara\0nowa\0
            stara, nowa = _normalizuj_sciezke(czesci[i + 1]), _normalizuj_sciezke(czesci[i + 2])
            if stara:
                wszystkie_sciezki.append(stara)
            if nowa and nowa != stara:
                wszystkie_sciezki.append(nowa)
            i += 3
        else:
            norm = _normalizuj_sciezke(sciezka)
            if norm:
                wszystkie_sciezki.append(norm)
            i += 1
    return True, plikow, dodane, usuniete, wszystkie_sciezki


def sciezki_z_patcha(patch_plik, cwd=None):
    """Posortowana lista znormalizowanych sciezek dotknietych przez patch."""
    ok, _plikow, _dod, _us, sciezki = _parsuj_numstat(patch_plik, cwd=cwd)
    return sorted(set(sciezki)) if ok else []


def analizuj_patch(patch_plik, tekst_paczki, cwd=None, wykluczone=None, zakazane_wzorce=None):
    """Analiza patcha przez `git apply --numstat -z` oraz sprawdzenie zakresu i plikow zakazanych.
    wykluczone: prefiksy z `wyklucz` pasa (model ich nie widzial); ich dotkniecie = plik zakazany.
    zakazane_wzorce: dodatkowe wzorce glob z `zakazane_wzorce` pasa (np. `scripts/*`)."""
    prefiksy = dozwolone_prefiksy(tekst_paczki)
    zakres_nieczytelny = prefiksy is None
    ok, plikow, dodane, usuniete, wszystkie_sciezki = _parsuj_numstat(patch_plik, cwd=cwd)
    if not ok:
        return pusty_patch_info(zakres_nieczytelny=zakres_nieczytelny)

    prefiksy_wykl = [str(w).replace("\\", "/") for w in (wykluczone or []) if str(w).strip()]
    wzorce_zak = _normalizuj_wzorce(zakazane_wzorce)
    zakazane = sorted({p for p in wszystkie_sciezki
                       if jest_zakazany(p, wzorce_zak) or any(p.startswith(w) for w in prefiksy_wykl)})
    if zakres_nieczytelny:
        poza_zakresem = []
    else:
        poza_zakresem = sorted({p for p in wszystkie_sciezki if not w_zakresie(p, prefiksy)})
    return {
        "plikow": plikow,
        "dodane": dodane,
        "usuniete": usuniete,
        "poza_zakresem": poza_zakresem,
        "zakazane": zakazane,
        "zakres_nieczytelny": zakres_nieczytelny,
    }


# --- worktree, bramka i galaz ---

def katalog_bramek(korzen, nazwa_pasa):
    """Katalog kopii bramki poza folderem pasa: <korzen>/_bramki/<nazwa_pasa>."""
    return Path(korzen) / "_bramki" / nazwa_pasa


def zdejmij_dowiazania(kopia, log=None):
    """Usuwa same dowiazania (junction, symlink) w drzewie kopii, nigdy ich cele. Zwraca liczbe usunietych.
    Powod: `git worktree remove --force` na worktree z junction oproznia cel dowiazania."""
    jest_junction = getattr(os.path, "isjunction", lambda _p: False)
    usuniete = 0
    kopia = Path(kopia)
    if not kopia.is_dir() or kopia.is_symlink() or jest_junction(kopia):
        return 0
    for rodzic, katalogi, pliki in os.walk(kopia, topdown=True, followlinks=False):
        zostaja = []
        for nazwa in katalogi:
            sc = os.path.join(rodzic, nazwa)
            if os.path.islink(sc) or jest_junction(sc):
                try:
                    os.rmdir(sc)                 # usuwa samo dowiazanie katalogu, cel zostaje
                    usuniete += 1
                except OSError as e:
                    if log:
                        log(f"nie zdjeto dowiazania {sc}: {e}", "WARN")
            else:
                zostaja.append(nazwa)
        katalogi[:] = zostaja
        for nazwa in pliki:
            sc = os.path.join(rodzic, nazwa)
            if os.path.islink(sc):
                try:
                    os.unlink(sc)
                    usuniete += 1
                except OSError as e:
                    if log:
                        log(f"nie zdjeto dowiazania {sc}: {e}", "WARN")
    return usuniete


def posprzataj_kopie(zrodlo, kopia, baza_dir, log):
    """Zawsze usuwa worktree bramki i jego folder wewnatrz baza_dir (takze po bledzie).
    Najpierw zdejmuje dowiazania, bo `git worktree remove --force` przez junction kasuje cel."""
    kopia = Path(kopia)
    try:
        n = zdejmij_dowiazania(kopia, log)
        if n:
            log(f"zdjeto {n} dowiazan w {kopia.name} przed usunieciem kopii", "WARN")
    except Exception as e:
        log(f"zdejmowanie dowiazan {kopia.name}: {type(e).__name__}: {e}; kopii nie usuwam przez git", "ERROR")
        zrodlo = None
    if zrodlo:
        try:
            git("-C", zrodlo, "worktree", "remove", "--force", str(kopia))
        except Exception as e:
            log(f"worktree remove {kopia.name}: {e}", "WARN")
        try:
            git("-C", zrodlo, "worktree", "prune")
        except Exception as e:
            log(f"worktree prune: {e}", "WARN")
    if os.path.lexists(kopia):
        for proba in range(3):
            try:
                usun(kopia, baza_dir)
                break
            except Exception as e:
                if proba == 2:
                    log(f"nie usunieto kopii {kopia}: {type(e).__name__}: {e}", "ERROR")
                else:
                    time.sleep(0.2)
        if zrodlo:
            try:
                git("-C", zrodlo, "worktree", "prune")
            except Exception:
                pass


def posprzataj_stare_bramki(zrodlo, pas_dir, log):
    """Sprzata pozostalosci po starej sciezce kopii bramki (<pas>/bramka)."""
    stare = Path(pas_dir) / "bramka"
    if not os.path.lexists(stare):
        return
    if stare.is_dir() and not stare.is_symlink():
        for wpis in sorted(stare.iterdir()):
            posprzataj_kopie(zrodlo, wpis, pas_dir, log)
        try:
            if not any(stare.iterdir()):
                usun(stare, pas_dir)
        except Exception as e:
            log(f"nie usunieto starego katalogu {stare}: {type(e).__name__}: {e}", "WARN")
    else:
        try:
            usun(stare, pas_dir)
        except Exception as e:
            log(f"nie usunieto starej sciezki {stare}: {type(e).__name__}: {e}", "WARN")


def _pasuje_gdy_sciezki(sciezki_patcha, gdy_sciezki):
    """True gdy ktora z dotknietych sciezek patcha pasuje do jednego z prefiksow w gdy_sciezki."""
    prefiksy = [_normalizuj_sciezke(p) for p in gdy_sciezki if str(p).strip()]
    if not prefiksy:
        return True
    for sc in sciezki_patcha or ():
        s = _normalizuj_sciezke(sc)
        if not s:
            continue
        for pref in prefiksy:
            if pref.endswith("/"):
                if s.startswith(pref):
                    return True
            elif s == pref or s.startswith(pref + "/"):
                return True
    return False


def _sciezki_z_indeksu(kopia):
    """Lista sciezek ze stagingu git w kopii (zapasowo, gdy sciezki_patcha nie zostaly przekazane)."""
    r = git("-C", str(kopia), "-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z")
    if r.returncode != 0:
        return []
    return sorted({_normalizuj_sciezke(s) for s in r.stdout.split("\0") if s.strip()})


def _rozpakuj_polecenie_bramki(wpis, domyslny_katalog):
    """Zamienia wpis z bramka.polecenia (lista albo slownik) na (cmd, katalog, gdy_sciezki) albo None."""
    if isinstance(wpis, list):
        if not wpis:
            return None
        return wpis, domyslny_katalog, None
    if isinstance(wpis, dict):
        cmd = wpis.get("polecenie")
        if not isinstance(cmd, list) or not cmd:
            return None
        kat = wpis.get("katalog")
        katalog_cmd = domyslny_katalog if kat is None or not str(kat).strip() else str(kat).strip()
        gdy = wpis.get("gdy_sciezki")
        if gdy is not None:
            if not isinstance(gdy, list) or not all(isinstance(x, str) and x.strip() for x in gdy):
                return None
        return cmd, katalog_cmd, gdy
    return None


def konfiguracja_przy_zakazanych(bramka_cfg):
    """Klucz bramka.przy_zakazanych: {gdy_tylko: [wzorce glob], polecenia: [jak bramka.polecenia], katalog?: str}.
    Zwraca slownik albo None (brak klucza albo zly ksztalt: zachowanie jak bez klucza)."""
    pz = (bramka_cfg or {}).get("przy_zakazanych")
    if not isinstance(pz, dict):
        return None
    gdy = pz.get("gdy_tylko")
    pol = pz.get("polecenia")
    if not isinstance(gdy, list) or not gdy or not all(isinstance(x, str) and x.strip() for x in gdy):
        return None
    if not isinstance(pol, list) or not pol:
        return None
    return pz


def wszystkie_pasuja(sciezki, wzorce):
    """True gdy kazda sciezka pasuje do ktoregos wzorca glob (fnmatch, `*` obejmuje tez `/`)."""
    wz = _normalizuj_wzorce(wzorce)
    return bool(sciezki) and bool(wz) and all(pasuje_do_wzorcow(s, wz) for s in sciezki)


def _uruchom_bramke(bramka_uruchom, kopia, wynik_dir, patch_plik):
    """Polecenia bramki; sciezki patcha liczone tylko, gdy sa polecenia z gdy_sciezki
    (atrapy w testach maja sygnature (bramka_cfg, kopia, wynik_dir))."""
    ma_warunkowe = any(
        isinstance(c, dict) and c.get("gdy_sciezki")
        for c in (bramka_uruchom.get("polecenia") or [])
    )
    if ma_warunkowe:
        sciezki = sciezki_z_patcha(patch_plik, cwd=kopia)
        return uruchom_polecenia_bramki(bramka_uruchom, kopia, wynik_dir, sciezki_patcha=sciezki)
    return uruchom_polecenia_bramki(bramka_uruchom, kopia, wynik_dir)


# --- srodowisko polecen bramki (Git przed System32) ---

def _klucz_path(env):
    return next((k for k in env if k.upper() == "PATH"), "PATH")


def _jest_katalogiem_git(katalog):
    return os.path.isdir(os.path.join(katalog, "usr", "bin")) or os.path.isdir(os.path.join(katalog, "bin"))


def znajdz_katalog_git(cfg, bramka_cfg):
    """Katalog instalacji Git: git_bash (bramka, potem globalny), rodzic `git` z PATH, C:\\Program Files\\Git."""
    kandydaci = []
    for zrodlo in (bramka_cfg or {}, cfg or {}):
        wartosc = zrodlo.get("git_bash")
        if isinstance(wartosc, str) and wartosc.strip():
            kandydaci.append(wartosc.strip())
    git_exe = shutil.which("git")
    if git_exe:
        # <Git>\cmd\git.exe albo <Git>\bin\git.exe; <Git>\mingw64\bin\git.exe jest o poziom glebiej
        katalog = Path(git_exe).resolve().parent.parent
        kandydaci.append(str(katalog))
        kandydaci.append(str(katalog.parent))
    kandydaci.append(DOMYSLNY_KATALOG_GIT)
    for kandydat in kandydaci:
        if _jest_katalogiem_git(kandydat):
            return Path(kandydat)
    return None


def srodowisko_bramki(cfg, bramka_cfg, log):
    """Kopia os.environ z katalogami Git (bin, usr\\bin, cmd) na poczatku PATH. Bez Git: bez zmian i ostrzezenie."""
    env = dict(os.environ)
    katalog_git = znajdz_katalog_git(cfg, bramka_cfg)
    if katalog_git is None:
        log("nie znaleziono Git (git_bash, git w PATH, C:\\Program Files\\Git): PATH bez zmian, "
            "bash moze wskazywac na WSL", "WARN")
        return env
    nowe = [str(katalog_git.joinpath(*p)) for p in PODKATALOGI_GIT if katalog_git.joinpath(*p).is_dir()]
    klucz = _klucz_path(env)
    norm = {os.path.normcase(os.path.normpath(n)) for n in nowe}
    reszta = [c for c in env.get(klucz, "").split(os.pathsep)
              if c and os.path.normcase(os.path.normpath(c)) not in norm]
    env[klucz] = os.pathsep.join(nowe + reszta)
    return env


def wersja_node(env):
    """Wynik `node --version` z PATH srodowiska bramki ('v22.23.5'), 'brak w PATH' albo opis bledu."""
    node = shutil.which("node", path=env.get(_klucz_path(env)))
    if not node:
        return "brak w PATH"
    try:
        r = subprocess.run([node, "--version"], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30,
                           creationflags=NO_WINDOW)
        return (r.stdout or r.stderr or "").strip() or f"kod {r.returncode}"
    except (OSError, subprocess.SubprocessError) as e:
        return f"blad: {type(e).__name__}"


def naglowek_srodowiska(env, ostrzezenia=()):
    """Tekst na poczatek bramka.log: wersja Node, pierwszy `bash` ze sciezki polecen bramki i ostrzezenia."""
    wersja = wersja_node(env)
    bash = shutil.which("bash", path=env.get(_klucz_path(env)))
    uwagi = "".join(f"{o}\n" for o in ostrzezenia)
    return f"=== srodowisko ===\nnode: {wersja}\nbash: {bash or 'brak w PATH'}\n{uwagi}\n"


# --- zgodnosc Node bramki z .nvmrc repozytorium ---

PLIKI_WERSJI_NODE = (".nvmrc", ".node-version")
RE_WERSJA_NODE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.\d+)?")


def wersja_node_repo(kopia):
    """(plik, wersja bez 'v') z .nvmrc albo .node-version w katalogu glownym kopii; None gdy brak pliku albo
    wartosc nie jest numerem wersji (aliasy `lts/*`, `node`: bez porownania)."""
    for nazwa in PLIKI_WERSJI_NODE:
        try:
            tekst = (Path(kopia) / nazwa).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        wartosc = next((w for w in (l.split("#", 1)[0].strip() for l in tekst.splitlines()) if w), "")
        if not RE_WERSJA_NODE.fullmatch(wartosc):
            return None
        return nazwa, (wartosc[1:] if wartosc[:1] in "vV" else wartosc)
    return None


def porownaj_node(wersja_bramki, wersja_repo):
    """True gdy wersje sa zgodne: major.minor, a przy samym major w repo tylko major. None gdy nie da sie
    porownac (np. Node bramki 'brak w PATH')."""
    m_b = RE_WERSJA_NODE.fullmatch(str(wersja_bramki or "").strip())
    m_r = RE_WERSJA_NODE.fullmatch(str(wersja_repo or "").strip())
    if not m_b or not m_r:
        return None
    if int(m_r.group(1)) != int(m_b.group(1)):
        return False
    if m_r.group(2) is None:
        return True
    if m_b.group(2) is None:
        return None
    return int(m_r.group(2)) == int(m_b.group(2))


def ostrzezenie_node(kopia, bramka_cfg, wersja=None):
    """Slownik {bramka, repo, plik}, gdy Node bramki rozni sie od .nvmrc/.node-version kopii; inaczej None.
    Node (wersja_node) uruchamiany tylko, gdy w kopii jest numer wersji do porownania; wersja: podana z gory."""
    z_repo = wersja_node_repo(kopia)
    if z_repo is None:
        return None
    plik, wersja_repo = z_repo
    if wersja is None:
        wersja = wersja_node(srodowisko_bramki(None, bramka_cfg, lambda *_a, **_k: None))
    wersja = str(wersja or "").strip()
    if porownaj_node(wersja, wersja_repo) is not False:
        return None
    return {"bramka": wersja[1:] if wersja[:1] in "vV" else wersja, "repo": wersja_repo, "plik": plik}


def opis_ostrzezenia_node(ostrz):
    return f"Node bramki {ostrz['bramka']}, repozytorium {ostrz['repo']} ({ostrz['plik']})"


def wyjscie_z_wsl(wyjscie):
    """True gdy wyjscie polecenia wyglada na awarie `bash` z WSL (uruchamiacz zamiast Git Bash)."""
    if "execvpe(/bin/bash) failed" in wyjscie:
        return True
    return any("WSL (" in linia for linia in wyjscie.splitlines()[:LINII_WSL])


def zachowaj_poprzednie(wynik_dir, log):
    """Przenosi AUTO.json i bramka.log do <wynik>\\_poprzednie\\<czas>\\. Zwraca folder albo None."""
    wynik_dir = Path(wynik_dir)
    pliki = [wynik_dir / n for n in ("AUTO.json", "bramka.log") if (wynik_dir / n).is_file()]
    if not pliki:
        return None
    nazwa = datetime.now().strftime("%Y%m%d-%H%M%S")
    cel = wynik_dir / "_poprzednie" / nazwa
    numer = 2
    while cel.exists():
        cel = wynik_dir / "_poprzednie" / f"{nazwa}-{numer}"
        numer += 1
    cel.mkdir(parents=True)
    for plik in pliki:
        shutil.move(str(plik), str(cel / plik.name))
    log(f"{wynik_dir.name}: ponowienie, stare {', '.join(p.name for p in pliki)} w {cel}")
    return cel


def uruchom_polecenia_bramki(bramka_cfg, kopia, wynik_dir, sciezki_patcha=None, env=None, spij=time.sleep,
                             przed_powtorzeniem=None):
    """Uruchamia polecenia bramki po kolei; zapisuje wyjscie do wynik_dir/bramka.log.
    Element bramka.polecenia to lista argumentow (uruchamiana w bramka.katalog) albo slownik
    {polecenie: [...], katalog?: str, gdy_sciezki?: [str, ...]}.
    env: srodowisko polecen; None = srodowisko_bramki z git_bash z bramka_cfg (ostrzezenie trafia do bramka.log).
    Oblane polecenie (kod != 0, bez awarii srodowiska i limitu czasu) bramka powtarza bramka.powtorz_oblane razy
    (domyslnie 1) po 30 s; przed powtorzeniem wola przed_powtorzeniem (None = bezpiecznik termiczny, gdy
    bramka_cfg ma `_korzen`). Wpis powtorzonego polecenia ma pole `proby` i wynik ostatniego przebiegu.
    Zwraca (status_bramki, powod, lista_wynikow)."""
    domyslny_katalog = str(bramka_cfg.get("katalog") or ".").strip() or "."
    polecenia = bramka_cfg.get("polecenia") or []
    if not polecenia and not (Path(kopia) / domyslny_katalog).is_dir():
        return "blad", f"brak_katalogu_bramki:{domyslny_katalog}", []
    powtorz = liczba_powtorzen(bramka_cfg)
    if przed_powtorzeniem is None and bramka_cfg.get("_korzen"):
        korzen_bramki = bramka_cfg["_korzen"]
        przed_powtorzeniem = lambda: czekaj_na_chlodzenie_przed_powtorzeniem(korzen_bramki)  # noqa: E731

    timeout_min = float(bramka_cfg.get("timeout_min", DOMYSLNY_TIMEOUT_MIN))
    deadline = time.monotonic() + max(1.0, timeout_min * 60.0)
    log_plik = Path(wynik_dir) / "bramka.log"
    ostrzezenia = []
    if env is None:
        env = srodowisko_bramki(None, bramka_cfg,
                                lambda tekst, poziom="INFO": ostrzezenia.append(f"[{poziom}] {tekst}"))
    log_plik.write_text(naglowek_srodowiska(env, ostrzezenia), encoding="utf-8")
    sciezka_programow = env.get(_klucz_path(env))

    kopia_res = Path(kopia).resolve()
    wyniki = []
    for wpis in polecenia:
        roz = _rozpakuj_polecenie_bramki(wpis, domyslny_katalog)
        if roz is None:
            return "blad", "zle_polecenie_bramki", wyniki
        cmd, katalog_cmd, gdy_sciezki = roz
        opis_cmd = " ".join(str(c) for c in cmd)

        if gdy_sciezki:
            if sciezki_patcha is None:
                sciezki_patcha = _sciezki_z_indeksu(kopia)
            if not _pasuje_gdy_sciezki(sciezki_patcha, gdy_sciezki):
                prefiksy_txt = ", ".join(str(p) for p in gdy_sciezki)
                powod_pom = f"pominiete (zmiana nie dotyczy {prefiksy_txt})"
                with open(log_plik, "a", encoding="utf-8") as f:
                    f.write(f"=== [{czas_iso()}] {opis_cmd} (cwd: {katalog_cmd}) ===\n")
                    f.write(f"{powod_pom}\n\n")
                wyniki.append({
                    "polecenie": opis_cmd,
                    "katalog": katalog_cmd,
                    "kod": None,
                    "sekundy": 0,
                    "pominiete": True,
                    "powod": powod_pom,
                })
                continue

        cwd = Path(kopia) / katalog_cmd
        cwd_res = cwd.resolve()
        if cwd_res != kopia_res and not wewnatrz(cwd_res, kopia_res):
            return "blad", f"zly_katalog_bramki:{katalog_cmd}", wyniki
        if not cwd.is_dir():
            return "blad", f"brak_katalogu_bramki:{katalog_cmd}", wyniki

        prog = str(cmd[0])
        znaleziony = shutil.which(prog, path=sciezka_programow)
        if znaleziony is None and os.path.isabs(prog) and os.path.isfile(prog):
            znaleziony = prog
        if znaleziony is None:
            with open(log_plik, "a", encoding="utf-8") as f:
                f.write(f"=== [{czas_iso()}] {opis_cmd} (cwd: {katalog_cmd}) ===\n")
                f.write(f"BLAD: nie znaleziono programu {prog!r}\n\n")
            return "blad", f"brak_programu:{prog}", wyniki

        wykonywalny = [znaleziony, *(str(c) for c in cmd[1:])]
        proba = 1
        while True:
            stan, wpis, kod = _uruchom_polecenie_raz(wykonywalny, opis_cmd, katalog_cmd, cwd, env, deadline,
                                                     log_plik)
            if proba > 1:
                wpis["proby"] = proba
            # powtarzamy tylko zwykle oblanie (kod != 0); nie: awaria srodowiska (WSL) ani limit czasu bramki
            if stan == "kod" and proba <= powtorz:
                with open(log_plik, "a", encoding="utf-8") as f:
                    f.write(f"=== [{czas_iso()}] powtorzenie {proba}/{powtorz}: {opis_cmd} (poprzedni kod={kod}), "
                            f"czekam {CZEKAJ_PRZED_POWTORZENIEM_S} s ===\n\n")
                spij(CZEKAJ_PRZED_POWTORZENIEM_S)
                if przed_powtorzeniem is not None:
                    przed_powtorzeniem()
                proba += 1
                continue
            break
        wyniki.append(wpis)
        if stan == "timeout":
            return "czerwona", "timeout_bramki", wyniki
        if stan == "wsl":
            return "czerwona", POWOD_SRODOWISKO, wyniki
        if stan == "kod":
            return "czerwona", f"polecenie_kod_{kod}", wyniki

    return "zielona", "ok", wyniki


def _uruchom_polecenie_raz(wykonywalny, opis_cmd, katalog_cmd, cwd, env, deadline, log_plik):
    """Jeden przebieg polecenia bramki z dopisaniem wyjscia do bramka.log.
    Zwraca (stan, wpis, kod); stan: 'ok' | 'kod' (oblane) | 'wsl' (awaria srodowiska) | 'timeout'."""
    pozostalo = deadline - time.monotonic()
    if pozostalo <= 0:
        with open(log_plik, "a", encoding="utf-8") as f:
            f.write(f"=== [{czas_iso()}] {opis_cmd} (cwd: {katalog_cmd}) ===\n")
            f.write("TIMEOUT: przekroczono limit czasu bramki przed uruchomieniem polecenia\n\n")
        wpis = {"polecenie": opis_cmd, "katalog": katalog_cmd, "kod": -1, "sekundy": 0, "pominiete": False}
        return "timeout", wpis, -1

    t0 = time.monotonic()
    try:
        r = subprocess.run(
            wykonywalny,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=pozostalo,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW | NISKI_PRIORYTET,
        )
    except subprocess.TimeoutExpired as e:
        sekundy = round(time.monotonic() - t0)
        czesc = e.stdout or ""
        if isinstance(czesc, bytes):
            czesc = czesc.decode("utf-8", errors="replace")
        with open(log_plik, "a", encoding="utf-8") as f:
            f.write(f"=== [{czas_iso()}] {opis_cmd} (cwd: {katalog_cmd}) ===\n")
            f.write(czesc)
            if czesc and not czesc.endswith("\n"):
                f.write("\n")
            f.write(f"=== TIMEOUT po {sekundy} s ===\n\n")
        wpis = {"polecenie": opis_cmd, "katalog": katalog_cmd, "kod": -1, "sekundy": sekundy, "pominiete": False}
        return "timeout", wpis, -1

    sekundy = round(time.monotonic() - t0)
    wyjscie = r.stdout or ""
    with open(log_plik, "a", encoding="utf-8") as f:
        f.write(f"=== [{czas_iso()}] {opis_cmd} (cwd: {katalog_cmd}) ===\n")
        f.write(wyjscie)
        if wyjscie and not wyjscie.endswith("\n"):
            f.write("\n")
        f.write(f"=== koniec: kod={r.returncode}, sekundy={sekundy} ===\n\n")
    wpis = {"polecenie": opis_cmd, "katalog": katalog_cmd, "kod": r.returncode, "sekundy": sekundy, "pominiete": False}
    if r.returncode == 0:
        return "ok", wpis, 0
    if wyjscie_z_wsl(wyjscie):
        return "wsl", wpis, r.returncode
    return "kod", wpis, r.returncode


def liczba_powtorzen(bramka_cfg):
    """bramka.powtorz_oblane: liczba calkowita >= 0 (0 wylacza); brak albo zla wartosc = 1."""
    wartosc = (bramka_cfg or {}).get("powtorz_oblane", DOMYSLNIE_POWTORZ_OBLANE)
    if isinstance(wartosc, bool) or not isinstance(wartosc, int) or wartosc < 0:
        return DOMYSLNIE_POWTORZ_OBLANE
    return wartosc


def powtorzone_polecenia(wyniki_polecen):
    """Polecenia, ktore bramka uruchomila wiecej niz raz (pole `proby` we wpisie)."""
    return [w.get("polecenie") for w in wyniki_polecen or () if int(w.get("proby") or 1) > 1]


RE_KONFLIKT_APPLY = (
    re.compile(r"^error: patch failed: (.+):\d+$"),
    re.compile(r"^error: (.+?): (?:patch does not apply|does not exist in index|already exists in .+"
               r"|does not match index|No such file or directory)$"),
    re.compile(r"^Applied patch to '(.+)' with conflicts\.$"),
    re.compile(r"^U (.+)$"),
)


def pliki_konfliktu(kopia, wyjscie_apply):
    """Posortowane sciezki, na ktorych `git apply --3way --index` nie wszedl (wyjscie gita i stan indeksu)."""
    pliki = set()
    for linia in (wyjscie_apply or "").splitlines():
        for wzor in RE_KONFLIKT_APPLY:
            m = wzor.match(linia.strip())
            if m:
                pliki.add(_normalizuj_sciezke(m.group(1)))
                break
    r = git("-C", str(kopia), "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=U", "-z")
    if r.returncode == 0:
        pliki.update(_normalizuj_sciezke(s) for s in r.stdout.split("\0") if s.strip())
    return sorted(p for p in pliki if p)


def rozwiaz_commit(zrodlo, hash_):
    """Pelny hash commita w repozytorium zrodlowym albo None (takze dla wartosci zaczynajacych sie od '-')."""
    hash_ = str(hash_ or "").strip()
    if not hash_ or hash_.startswith("-"):
        return None
    r = git("-C", zrodlo, "rev-parse", "--verify", "-q", f"{hash_}^{{commit}}")
    wynik = r.stdout.strip()
    return wynik if r.returncode == 0 and wynik else None


def wybierz_galaz(kopia, id_):
    baza_nazwy = f"gemini-{id_}"
    kandydat = baza_nazwy
    numer = 2
    while git("-C", kopia, "show-ref", "--verify", "-q", f"refs/heads/{kandydat}").returncode == 0:
        kandydat = f"{baza_nazwy}-{numer}"
        numer += 1
    return kandydat


def utworz_galaz(kopia, id_, baza_hash, done):
    """Tworzy galaz gemini-<ID> (lub -2, -3...) i commit z nalozonego indeksu."""
    galaz = wybierz_galaz(kopia, id_)
    git_ok("-C", kopia, "checkout", "-b", galaz)
    pods = " ".join(str((done or {}).get("podsumowanie") or "").split())
    if len(pods) > LIMIT_OPISU_COMMITA:
        pods = pods[:LIMIT_OPISU_COMMITA - 3].rstrip() + "..."
    opis = f"{id_}: {pods} (Gemini, baza {baza_hash[:10]})"
    git_ok(
        "-C", kopia,
        "-c", "user.name=gemini_lane",
        "-c", "user.email=gemini-lane@localhost",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--no-verify",
        "--author=gemini_lane <gemini-lane@localhost>",
        "-m", opis,
    )
    commit_hash = git_ok("-C", kopia, "rev-parse", "HEAD")
    return galaz, commit_hash


def liczba_odebranych_z_kodem(pas_dir, pomin_dir):
    """Liczba folderow wyniku w pasie, ktore maja ODBIOR.md i nie sa oznaczone jako recenzja/dokument."""
    output = Path(pas_dir) / "output"
    if not output.is_dir():
        return 0
    licznik = 0
    for d in output.iterdir():
        if not d.is_dir() or d.name.startswith("_") or d == pomin_dir or not (d / "ODBIOR.md").is_file():
            continue
        auto = wczytaj_json_bezpiecznie(d / "AUTO.json")
        if auto and auto.get("powod") in ("typ_recenzja", "typ_dokument"):
            continue
        licznik += 1
    return licznik


def ocen_poziom(bramka, powod, patch_info, tekst_paczki, bramka_cfg, pas_dir, wynik_dir, id_):
    if bramka == "wstrzymana":
        return "C", ["pliki_zakazane:" + ",".join(patch_info.get("zakazane") or [])]
    if bramka in ("czerwona", "blad"):
        return "zwrot", ([powod] if powod else [])
    if bramka == "nie_dotyczy":
        return None, []

    powody_c = []
    if patch_info.get("zakazane"):
        powody_c.append("pliki_zakazane:" + ",".join(patch_info["zakazane"]))
    if tekst_paczki and RE_RYZYKO_KRYTYCZNE.search(tekst_paczki):
        powody_c.append("ryzyko_krytyczne")

    powody_b = []
    if patch_info.get("poza_zakresem"):
        powody_b.append("poza_zakresem:" + ",".join(patch_info["poza_zakresem"]))
    limit_linii = int(bramka_cfg.get("limit_linii", DOMYSLNY_LIMIT_LINII))
    limit_plikow = int(bramka_cfg.get("limit_plikow", DOMYSLNY_LIMIT_PLIKOW))
    linie = int(patch_info.get("dodane", 0)) + int(patch_info.get("usuniete", 0))
    if linie > limit_linii:
        powody_b.append(f"limit_linii:{linie}>{limit_linii}")
    if int(patch_info.get("plikow", 0)) > limit_plikow:
        powody_b.append(f"limit_plikow:{patch_info['plikow']}>{limit_plikow}")
    odebrane = liczba_odebranych_z_kodem(pas_dir, wynik_dir)
    if odebrane < KALIBRACJA_PACZEK:
        powody_b.append(f"pierwsze_paczki:{odebrane + 1}/{KALIBRACJA_PACZEK}")
    if int(hashlib.sha1(id_.encode("utf-8")).hexdigest(), 16) % 5 == 0:
        powody_b.append("losowa_kontrola")

    if powody_c:
        return "C", powody_c + powody_b
    if powody_b:
        return "B", powody_b
    return "A", []


def zapisz_szkic(wynik_dir, poziom, bramka, galaz, testy_zak=None, ostrz_node=None):
    """6 linii szkicu ODBIOR.md; przy testach z bramka.przy_zakazanych jedna linia wiecej z ich wynikiem,
    przy Node bramki innym niz .nvmrc repozytorium jedna linia wiecej z ostrzezeniem."""
    linie = [
        "przyjeta:",
        f"poziom: {poziom}" if poziom else "poziom:",
        f"bramka: {bramka}" if bramka else "bramka:",
        f"galaz: {galaz}" if galaz else "galaz:",
        "min_odbioru:",
        "uwagi:",
    ]
    if testy_zak:
        linie.insert(3, f"testy_przy_zakazanych: {testy_zak} (bramka.log)")
    if ostrz_node:
        linie.insert(linie.index("min_odbioru:"), f"ostrzezenie_node: {opis_ostrzezenia_node(ostrz_node)}")
    (Path(wynik_dir) / "ODBIOR_szkic.md").write_text("\n".join(linie) + "\n", encoding="utf-8")


# --- glowne przetwarzanie jednego wyniku ---

def _wykryj_nie_dotyczy(pas, pas_dir, wynik_dir, id_, done, tekst_paczki, ponow=False):
    """Zwraca powod 'nie_dotyczy' albo None, jesli wynik podlega bramce.
    ponow: status `czesciowo` tez podlega bramce (o ile jest zmiany.patch)."""
    if not pas.get("zrodlo"):
        return "pas_bez_zrodla"
    if not pas.get("bramka"):
        return "brak_konfiguracji_bramki"
    if done is None:
        return "status_blad_done"
    if str(done.get("model") or "").strip().lower() == "relay":
        return "odmowa_relaya"
    status = str(done.get("status") or "").strip()
    if status != "ok" and not (ponow and status == "czesciowo"):
        return f"status_{status or 'nieznany'}"
    typ = typ_paczki(pas_dir, id_, tekst_paczki, ma_zrodlo=True)
    if typ in ("recenzja", "dokument"):
        return f"typ_{typ}"
    patch_plik = Path(wynik_dir) / "zmiany.patch"
    if not patch_plik.is_file():
        return "brak_patcha"
    try:
        if not patch_plik.read_text(encoding="utf-8", errors="replace").strip():
            return "pusty_patch"
    except OSError:
        return "brak_patcha"
    return None


def _znajdz_baze(pas_dir, id_, done):
    baza = str((done or {}).get("baza") or "").strip()
    if baza and baza.lower() != "null":
        return baza
    baza_json = wczytaj_json_bezpiecznie(Path(pas_dir) / "prace" / id_ / "BAZA.json")
    if baza_json and baza_json.get("hash"):
        return str(baza_json["hash"]).strip()
    return None


def _loguj_pauze(log, nazwa_pasa, wynik_dir, p, dry_run=False):
    pref = "[dry-run]" if dry_run else ""
    kto = p.get("kto") or "nieznany"
    powod = p.get("powod") or "-"
    do = p.get("do") or "?"
    log(f"{pref}[{nazwa_pasa}] {Path(wynik_dir).name}: bramka czeka: pauza ({kto}: {powod}) do {do}")


def przetworz_wynik(cfg, nazwa_pasa, wynik_dir, log, dry_run=False, ponow=False, baza_bramki=None):
    """baza_bramki: pelny hash commita (--baza), na ktorym powstaje kopia bramki zamiast bazy wyniku."""
    korzen = Path(cfg["korzen"])
    pas = cfg["pasy"][nazwa_pasa]
    pas_dir = korzen / nazwa_pasa
    wynik_dir = Path(wynik_dir)
    zrodlo = pas.get("zrodlo")
    bramka_cfg = pas.get("bramka") if isinstance(pas.get("bramka"), dict) else {}

    if trwa_auto(wynik_dir):
        log(f"[{nazwa_pasa}] {wynik_dir.name}: AUTO_trwa swiezy, pomijam")
        return None

    p = pauza.aktywna(korzen=korzen)
    if p:
        _loguj_pauze(log, nazwa_pasa, wynik_dir, p, dry_run=dry_run)
        return None

    done = wczytaj_json_bezpiecznie(wynik_dir / "DONE.json")
    id_ = id_z_folderu(wynik_dir, done)
    tekst_paczki = wczytaj_paczke_md(pas_dir, id_) if RE_ID.fullmatch(id_) else None
    powod_nd = _wykryj_nie_dotyczy(pas, pas_dir, wynik_dir, id_, done, tekst_paczki, ponow=ponow)

    if dry_run:
        if powod_nd:
            log(f"[dry-run][{nazwa_pasa}] {wynik_dir.name}: zapisalbym AUTO.json (nie_dotyczy: {powod_nd})")
        else:
            baza = _znajdz_baze(pas_dir, id_, done)
            na_bazie = f", baza bramki {baza_bramki[:10]}" if baza_bramki else ""
            log(f"[dry-run][{nazwa_pasa}] {wynik_dir.name}: uruchomilbym bramke dla {id_} "
                f"(baza {(baza or '-')[:10]}{na_bazie})")
        return None

    start = czas_iso()
    znacznik = wynik_dir / "AUTO_trwa"
    znacznik.write_text(f"{start} pid={os.getpid()}\n", encoding="utf-8")

    baza_hash = _znajdz_baze(pas_dir, id_, done)
    patch_info = pusty_patch_info()
    wyniki_polecen = []
    bramka_status = "blad"
    powod = ""
    galaz = None
    commit_hash = None
    konflikty = None
    testy_zak = None            # wynik polecen bramka.przy_zakazanych: zielone / czerwone / blad
    ostrz_node = None           # Node bramki inny niz .nvmrc kopii: {bramka, repo, plik}
    kopia = None
    bramki_root = korzen / "_bramki"
    bramki_pasa = katalog_bramek(korzen, nazwa_pasa)

    try:
        if ponow:
            zachowaj_poprzednie(wynik_dir, log)
        if powod_nd is not None:
            bramka_status = "nie_dotyczy"
            powod = powod_nd
        else:
            if not RE_ID.fullmatch(id_):
                bramka_status, powod = "blad", f"niedozwolone_id:{id_}"
            elif baza_bramki is None and (not baza_hash or baza_hash.startswith("-")):
                bramka_status, powod = "blad", "brak_bazy"
            else:
                # z --baza pierwotna baza jest tylko informacja w AUTO.json, kopia idzie z baza_bramki
                pelna_baza = rozwiaz_commit(zrodlo, baza_hash)
                if pelna_baza is None and baza_bramki is None:
                    bramka_status, powod = "blad", "nieznana_baza"
                else:
                    baza_hash = pelna_baza or baza_hash
                    baza_kopii = baza_bramki or baza_hash
                    kopia_kandydat = bramki_pasa / id_
                    if not wewnatrz(bramki_pasa, bramki_root) or not wewnatrz(kopia_kandydat, bramki_pasa):
                        raise ValueError(f"sciezka kopii poza katalogiem bramek: {kopia_kandydat}")
                    posprzataj_stare_bramki(zrodlo, pas_dir, log)
                    bramki_pasa.mkdir(parents=True, exist_ok=True)
                    if os.path.lexists(kopia_kandydat):
                        posprzataj_kopie(zrodlo, kopia_kandydat, bramki_pasa, log)
                    else:
                        git("-C", zrodlo, "worktree", "prune")

                    # kopia bramki to zawsze swiezy worktree z bazy (prace\<ID> nie jest potrzebne)
                    kopia = kopia_kandydat
                    git_ok("-C", zrodlo, "worktree", "add", "--detach", str(kopia_kandydat), baza_kopii)

                    patch_plik = wynik_dir / "zmiany.patch"
                    patch_info = analizuj_patch(patch_plik, tekst_paczki, cwd=kopia,
                                                wykluczone=pas.get("wyklucz"),
                                                zakazane_wzorce=pas.get("zakazane_wzorce"))

                    # patch rusza pliki zakazane (np. package.json, skrypty instalacji): zwyklych polecen bramki
                    # nie uruchamiamy automatycznie, decyduje agent pasma (poziom C). Wyjatek: wszystkie pliki
                    # zakazane pasuja do bramka.przy_zakazanych.gdy_tylko - wtedy tylko polecenia z tego klucza.
                    pz = konfiguracja_przy_zakazanych(bramka_cfg) if patch_info["zakazane"] else None
                    if pz is not None and not wszystkie_pasuja(patch_info["zakazane"], pz["gdy_tylko"]):
                        pz = None
                    r_apply = None if patch_info["zakazane"] and pz is None else \
                        git("-C", kopia, "apply", "--3way", "--index", str(patch_plik))
                    if r_apply is None:
                        bramka_status, powod = "wstrzymana", "pliki_zakazane"
                    elif r_apply.returncode != 0 and pz is not None:
                        err_txt = "\n".join(t.strip() for t in (r_apply.stderr, r_apply.stdout) if t and t.strip())
                        if baza_bramki is not None:
                            konflikty = pliki_konfliktu(kopia, err_txt)
                        testy_zak = "blad"
                        bramka_status, powod = "wstrzymana", "pliki_zakazane_testy_blad"
                        (wynik_dir / "bramka.log").write_text(
                            f"=== [{czas_iso()}] git apply --3way --index ===\n{err_txt}\n",
                            encoding="utf-8",
                        )
                    elif r_apply.returncode != 0:
                        err_txt = "\n".join(t.strip() for t in (r_apply.stderr, r_apply.stdout) if t and t.strip())
                        if baza_bramki is not None:
                            konflikty = pliki_konfliktu(kopia, err_txt)
                            bramka_status = "blad"
                            powod = "patch_nie_wchodzi_na_baze"
                            if konflikty:
                                powod += ":" + ",".join(konflikty)
                        else:
                            bramka_status = "czerwona"
                            powod = "patch_sie_nie_naklada"
                        (wynik_dir / "bramka.log").write_text(
                            f"=== [{czas_iso()}] git apply --3way --index ===\n{err_txt}\n",
                            encoding="utf-8",
                        )
                    else:
                        stany_mod = (
                            zapewnij_moduly(pas, bramki_pasa, log, nazwa_pasa, repo=kopia)
                            if pas.get("moduly") else {}
                        )
                        if "brak" in stany_mod.values() and pz is not None:
                            testy_zak = "blad"
                            bramka_status, powod = "wstrzymana", "pliki_zakazane_testy_blad"
                        elif "brak" in stany_mod.values():
                            bramka_status = "blad"
                            powod = "brak_modulow"
                        else:
                            # globalny git_bash i korzen (bezpiecznik przed powtorzeniem) ida w kopii bramka_cfg:
                            # atrapy w testach maja stara sygnature (bramka_cfg, kopia, wynik_dir)
                            bramka_uruchom = dict(bramka_cfg)
                            if not bramka_uruchom.get("git_bash") and cfg.get("git_bash"):
                                bramka_uruchom["git_bash"] = cfg["git_bash"]
                            bramka_uruchom["_korzen"] = str(korzen)
                            if pz is not None:
                                bramka_uruchom["polecenia"] = pz["polecenia"]
                                if str(pz.get("katalog") or "").strip():
                                    bramka_uruchom["katalog"] = str(pz["katalog"]).strip()
                            bramka_status, powod, wyniki_polecen = _uruchom_bramke(
                                bramka_uruchom, kopia, wynik_dir, patch_plik
                            )
                            # tylko informacja: status i poziom bramki bez zmian, blad sprawdzenia tez
                            try:
                                ostrz_node = ostrzezenie_node(kopia, bramka_uruchom)
                            except Exception as e:
                                log(f"[{nazwa_pasa}] {wynik_dir.name}: sprawdzenie .nvmrc: {type(e).__name__}: {e}",
                                    "WARN")
                            if ostrz_node:
                                with open(wynik_dir / "bramka.log", "a", encoding="utf-8") as f:
                                    f.write(f"[WARN] ostrzezenie_node: {opis_ostrzezenia_node(ostrz_node)}\n")
                            if pz is not None:
                                testy_zak = {"zielona": "zielone", "czerwona": "czerwone"}.get(bramka_status, "blad")
                                bramka_status = "wstrzymana"
                                powod = f"pliki_zakazane_testy_{testy_zak}"
                            elif bramka_status == "zielona" and bramka_cfg.get("galaz_po_zielonej", True):
                                galaz, commit_hash = utworz_galaz(kopia, id_, baza_kopii, done)
    except Exception as e:
        opis = f"{type(e).__name__}: {e}"[:300]
        log(f"[{nazwa_pasa}] {wynik_dir.name}: nieprzewidziany blad: {opis}", "ERROR")
        bramka_status = "blad"
        powod = opis
        galaz = None
        commit_hash = None
    finally:
        if kopia is not None:
            posprzataj_kopie(zrodlo, kopia, bramki_pasa, log)
        poziom, powody = ocen_poziom(
            bramka_status, powod, patch_info, tekst_paczki, bramka_cfg, pas_dir, wynik_dir, id_
        )
        powtorzone = powtorzone_polecenia(wyniki_polecen)
        log_zak = str(wynik_dir / "bramka.log") if testy_zak else None
        wynik = {
            "id": id_,
            "baza": baza_hash,
            **({"baza_bramki": baza_bramki} if baza_bramki else {}),
            "bramka": bramka_status,
            "powod": powod,
            **({"konflikty": konflikty} if konflikty is not None else {}),
            **({"testy_przy_zakazanych": testy_zak, "testy_przy_zakazanych_log": log_zak} if testy_zak else {}),
            **({"powtorzone": powtorzone} if powtorzone else {}),
            **({"ostrzezenie_node": ostrz_node} if ostrz_node else {}),
            "polecenia": wyniki_polecen,
            "patch": patch_info,
            "poziom": poziom,
            "powody": powody,
            "galaz": galaz,
            "commit": commit_hash,
            "start": start,
            "koniec": czas_iso(),
        }
        try:
            zapisz_szkic(wynik_dir, poziom, bramka_status, galaz, testy_zak=testy_zak, ostrz_node=ostrz_node)
            zapisz_json(wynik_dir / "AUTO.json", wynik)
            log(f"[{nazwa_pasa}] {wynik_dir.name}: bramka={bramka_status}, poziom={poziom or '-'}, "
                f"powod={powod or '-'}, galaz={galaz or '-'}")
        finally:
            try:
                znacznik.unlink(missing_ok=True)
            except OSError:
                pass
    return wynik


def czekaj_na_chlodzenie_przed_powtorzeniem(korzen, spij=time.sleep, zegar=time.time):
    """Przed powtorzeniem oblanego polecenia bramka czeka na bezpiecznik termiczny (wiadra, najdluzej 20 min).
    W czasie czekania utrzymuje _logi/bramka_czeka.json; blokade odswieza StraznikBlokady. Blad nie zatrzymuje."""
    kto = "bramka (powtorzenie)"

    def przy_czekaniu():
        wiadra.oznacz_bramka_czeka(korzen, kto, zegar())

    try:
        cfg_wyk = wiadra.wczytaj_cfg_wyk(korzen)
        return wiadra.czekaj_na_chlodzenie(korzen, wiadra.konfiguracja(cfg_wyk), kto, spij=spij, zegar=zegar,
                                           przy_czekaniu=przy_czekaniu)
    except Exception:       # wiadra nie moga zatrzymac bramki
        return None
    finally:
        wiadra.usun_bramka_czeka(korzen)


def czekaj_na_prace_lokalna(korzen, nazwa_pasa, blokada, log, spij=time.sleep, zegar=time.time):
    """Bramka liczy sie do wspolnego limitu pracy lokalnej (wiadra: lokalne.max_razem; czeka najdluzej 60 min)
    i podlega bezpiecznikowi termicznemu (najdluzej 20 min); potem rusza mimo to z wpisem w logu. W czasie
    czekania odswieza blokade bramki i znacznik _logi/bramka_czeka.json (czekaj.py nie liczy wtedy czasu)."""
    kto = f"bramka {nazwa_pasa}"

    def przy_czekaniu():
        wiadra.oznacz_bramka_czeka(korzen, kto, zegar())
        odswiez_blokade(blokada, zegar())

    try:
        cfg_wyk = wiadra.wczytaj_cfg_wyk(korzen)
        wiadra.czekaj_na_miejsce_lokalne(korzen, cfg_wyk, kto, wypisz=log, spij=spij, zegar=zegar,
                                         przy_czekaniu=przy_czekaniu)
        pomiar = wiadra.czekaj_na_chlodzenie(korzen, wiadra.konfiguracja(cfg_wyk), kto, wypisz=log, spij=spij,
                                             zegar=zegar, przy_czekaniu=przy_czekaniu)
    except Exception as e:      # wiadra nie moga zatrzymac bramki
        log(f"[{nazwa_pasa}] wiadra: {type(e).__name__}: {e}", "WARN")
        return None
    finally:
        wiadra.usun_bramka_czeka(korzen)
        odswiez_blokade(blokada, zegar())
    log(f"[{nazwa_pasa}] start bramki: temp_c={pomiar.get('temp_c')}, cpu_proc={pomiar.get('cpu_proc')}")
    return pomiar


def znajdz_wyniki(pas_dir, wynik_arg=None, ponow=False):
    """Wyniki do przetworzenia. ponow (z wynik_arg): bierze wynik takze z istniejacym AUTO.json."""
    output = Path(pas_dir) / "output"
    if wynik_arg:
        sciezka = Path(wynik_arg)
        if not sciezka.is_dir():
            sciezka = output / wynik_arg
        if not sciezka.is_dir() or not (sciezka / "DONE.json").is_file():
            return []
        if (sciezka / "AUTO.json").is_file() and not ponow:
            return []
        return [sciezka]
    if not output.is_dir():
        return []
    return sorted(
        d for d in output.iterdir()
        if d.is_dir() and not d.name.startswith("_")
        and (d / "DONE.json").is_file() and not (d / "AUTO.json").is_file()
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description="Automat odbioru kolejki paczek z kodem")
    ap.add_argument("--config", required=True)
    ap.add_argument("--pas", required=True)
    ap.add_argument("--wynik", help="konkretny folder wyniku (nazwa lub sciezka)")
    ap.add_argument("--ponow", action="store_true",
                    help="z --wynik: uruchom bramke ponownie, takze gdy jest AUTO.json (stary do _poprzednie)")
    ap.add_argument("--baza", metavar="HASH",
                    help="z --ponow: uruchom bramke na tym commicie repozytorium zrodlowego zamiast na bazie wyniku")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.ponow and not args.wynik:
        wypisz("--ponow wymaga --wynik <folder>")
        return 2
    if args.baza is not None and not args.ponow:
        wypisz("--baza wymaga --ponow (i --wynik <folder>)")
        return 2

    try:
        cfg = wczytaj_config(args.config)
        korzen = Path(cfg["korzen"])
        if args.pas not in cfg["pasy"]:
            raise KeyError(args.pas)
    except (OSError, ValueError, KeyError, TypeError) as e:
        wypisz(f"zla konfiguracja {args.config}: {e}")
        return 2

    pas_dir = korzen / args.pas
    if not pas_dir.is_dir():
        wypisz(f"brak folderu pasa {pas_dir}")
        return 2

    baza_bramki = None
    if args.baza is not None:
        zrodlo = cfg["pasy"][args.pas].get("zrodlo")
        if not zrodlo:
            wypisz(f"--baza: pas {args.pas} nie ma repozytorium zrodlowego (zrodlo)")
            return 2
        baza_bramki = rozwiaz_commit(zrodlo, args.baza)
        if baza_bramki is None:
            wypisz(f"--baza: nie ma commita {args.baza!r} w repozytorium zrodlowym {zrodlo}")
            return 2

    log = Dziennik(korzen / "_logi" / "bramka.log", args.dry_run)
    blokada = korzen / "_logi" / "bramka.lock"

    if args.dry_run:
        if blokada_zajeta(blokada):
            log(f"[dry-run][{args.pas}] blokada bramki zajeta, zakonczylbym bez zmian")
            return 0
        wyniki = znajdz_wyniki(pas_dir, args.wynik, ponow=args.ponow)
        if not wyniki:
            log(f"[dry-run][{args.pas}] brak wynikow do przetworzenia")
            return 0
        for w in wyniki:
            przetworz_wynik(cfg, args.pas, w, log, dry_run=True, ponow=args.ponow, baza_bramki=baza_bramki)
        return 0

    p = pauza.aktywna(korzen=korzen)
    if p:
        for w in znajdz_wyniki(pas_dir, args.wynik, ponow=args.ponow):
            if not trwa_auto(w):
                _loguj_pauze(log, args.pas, w, p, dry_run=False)
        return 0

    if not zajmij_blokade(blokada, log):
        log(f"[{args.pas}] inna bramka trwa (blokada), koncze")
        return 0
    try:
        # straznik odswieza bramka.lock przez caly czas trzymania blokady (czekanie, bramki, powtorzenia),
        # zeby blokada nie wygasla po 90 min i druga bramka jej nie przejela
        with StraznikBlokady(blokada):
            pas_cfg = cfg["pasy"][args.pas]
            if pas_cfg.get("zrodlo"):
                posprzataj_stare_bramki(pas_cfg.get("zrodlo"), pas_dir, log)
            wyniki = znajdz_wyniki(pas_dir, args.wynik, ponow=args.ponow)
            if wyniki and pas_cfg.get("zrodlo"):
                czekaj_na_prace_lokalna(korzen, args.pas, blokada, log)
            for w in wyniki:
                przetworz_wynik(cfg, args.pas, w, log, dry_run=False, ponow=args.ponow, baza_bramki=baza_bramki)
    finally:
        zwolnij_blokade(blokada)
    return 0


if __name__ == "__main__":
    sys.exit(main())
