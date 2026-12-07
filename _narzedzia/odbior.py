"""Odbior wynikow z pasow kolejki, odswiezanie kopii repo i sprzatanie kopii roboczych paczek (prace/).

Uzycie: python -I odbior.py --config pasy.json [--dry-run]
Uruchamiany co 10 minut z Harmonogramu zadan (pythonw.exe -I), wiec wszystko
wazne trafia do <korzen>\\_logi\\odbior.log.

Kody wyjscia: 0 - ok (lub inny przebieg trwa), 1 - blad w co najmniej jednym
pasie, 2 - zla konfiguracja.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

# -I wylacza katalog skryptu ze sciezki importu, a potrzebujemy eksport.py
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eksport  # noqa: E402
import pauza  # noqa: E402
import ustawienia  # noqa: E402
from eksport import Dziennik, NO_WINDOW, wczytaj_config, wypisz, zapisz_json  # noqa: E402

ZAWIESZENIE_S = 6 * 3600     # paczka bez DONE.json starsza niz 6 h
PRACE_MAX_S = 3 * 24 * 3600  # kopia robocza paczki bez ODBIOR.md: usuwana 3 dni po DONE.json
BLOKADA_MAX_S = 30 * 60      # starsza blokada jest martwa
AUTO_CZEKAJ_S = 45 * 60      # w pasie z bramka czekamy na AUTO.json najwyzej 45 minut
CLI_TIMEOUT_S = 60
LIMIT_PODSUMOWANIA = 300
RE_TASK = re.compile(ustawienia.WZORZEC_ZADANIA)


def czas():
    return datetime.now().isoformat(timespec="seconds")


# --- blokada przed rownoleglymi przebiegami ---

def zajmij_blokade(plik, log):
    plik.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(plik, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                wiek = time.time() - plik.stat().st_mtime
            except FileNotFoundError:
                continue
            if wiek < BLOKADA_MAX_S:
                return False
            log(f"martwa blokada ({int(wiek)} s), przejmuje", "WARN")
            try:
                plik.unlink()
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        return True
    return False


def zwolnij_blokade(plik):
    try:
        if plik.read_text().strip() == str(os.getpid()):
            plik.unlink()
    except OSError:
        pass


# --- stan pasa i _nowe.json ---

def wczytaj_stan(plik):
    """Stan: {"odebrane": [nazwy], "zawieszone": [nazwy]}. Zepsuty plik = wyjatek."""
    if not plik.exists():
        return {"odebrane": [], "zawieszone": []}
    with open(plik, encoding="utf-8-sig") as f:
        dane = json.load(f)
    if isinstance(dane, list):  # starszy format: sama lista odebranych
        dane = {"odebrane": dane}
    if not isinstance(dane, dict):
        raise ValueError(f"nieprawidlowy stan: {plik}")
    return {"odebrane": list(dane.get("odebrane", [])),
            "zawieszone": list(dane.get("zawieszone", []))}


def wyczysc_odebrane(korzen, log):
    """Usuwa z _nowe.json wpisy wynikow, ktore maja juz ODBIOR.md (agent odebral sam, bez przekaznika)."""
    plik = Path(korzen) / "_nowe.json"
    try:
        with open(plik, encoding="utf-8-sig") as f:
            lista = json.load(f)
    except (OSError, ValueError):
        return 0
    if not isinstance(lista, list):
        return 0
    zostaje = [w for w in lista if not (isinstance(w, dict) and w.get("pas") and w.get("folder") and
                                        any((Path(korzen) / str(w["pas"]) / "output" / str(w["folder"]) / n).is_file()
                                            for n in ("ODBIOR.md", "POWIADOMIONY")))]
    if len(zostaje) != len(lista):
        zapisz_json(plik, zostaje)
        log(f"_nowe.json: usunieto {len(lista) - len(zostaje)} wpisow wynikow juz odebranych")
    return len(lista) - len(zostaje)


def dopisz_nowe(korzen, wpis, log):
    """Dopisuje do _nowe.json; inny proces moze plik czyscic, wiec czytamy swiezo."""
    plik = korzen / "_nowe.json"
    lista = []
    if plik.exists():
        try:
            with open(plik, encoding="utf-8-sig") as f:
                lista = json.load(f)
            if not isinstance(lista, list):
                raise ValueError("to nie jest lista")
        except (OSError, ValueError) as e:
            log(f"_nowe.json nieczytelny ({e}); kopia w _nowe.json.bad", "ERROR")
            try:
                os.replace(plik, korzen / "_nowe.json.bad")
            except OSError:
                pass
            lista = []
    lista.append(wpis)
    zapisz_json(plik, lista)


# --- DONE.json, AUTO.json i zaczep notatek ---

def skroc(tekst, limit=LIMIT_PODSUMOWANIA):
    tekst = " ".join(str(tekst).split())
    if len(tekst) > limit:
        tekst = tekst[:limit - 3].rstrip() + "..."
    return tekst


def wczytaj_done(plik):
    """Zwraca (id, status, podsumowanie); zly JSON daje status blad-done."""
    try:
        with open(plik, encoding="utf-8-sig") as f:
            dane = json.load(f)
        if not isinstance(dane, dict):
            raise ValueError("DONE.json nie jest obiektem")
    except (OSError, ValueError):
        return "", "blad-done", ""
    return (str(dane.get("id") or ""),
            str(dane.get("status") or "nieznany"),
            str(dane.get("podsumowanie") or ""))


def wczytaj_auto(plik):
    """Zwraca slownik z AUTO.json albo None, gdy pliku brak lub jest nieczytelny."""
    if not plik.is_file():
        return None
    try:
        with open(plik, encoding="utf-8-sig") as f:
            dane = json.load(f)
        return dane if isinstance(dane, dict) else None
    except (OSError, ValueError):
        return None


def numer_zadania(*teksty):
    for t in teksty:
        m = RE_TASK.search(t or "")
        if m:
            return m.group(0)
    return None


def zaczep_notatek(cfg):
    """Konfiguracja opcjonalnego zaczepu notatek (klucz `zaczep_notatek` w pasy.json) albo None = wylaczony.

    Zaczep to dowolne polecenie (np. CLI systemu zadan), ktore dostaje notatke o wyniku paczki:
    `<polecenie...> --json-file <plik> --actor <aktor> --reason "gemini_lane odbior"`, gdzie plik JSON ma pola
    `id` (numer zadania z ID paczki) i `text`. Sukces = kod 0 i `"ok": true` na wyjsciu. Domyslnie wylaczony."""
    z = cfg.get("zaczep_notatek") if isinstance(cfg, dict) else None
    if not isinstance(z, dict) or not z.get("wlaczony", True) or not z.get("polecenie"):
        return None
    return z


def wywolaj_zaczep(cfg, pas, folder, task, id_, status, podsumowanie, log, auto=None):
    """Notatka o wyniku przez zaczep notatek. True tylko przy kodzie 0 i "ok": true."""
    zaczep = zaczep_notatek(cfg) or {}
    pods = skroc(podsumowanie)
    if pods.endswith(".") and not pods.endswith("..."):
        pods = pods[:-1]  # format dodaje wlasna kropke
    if auto is not None:
        bramka = auto.get("bramka") or "-"
        poziom = auto.get("poziom") or "-"
        galaz = auto.get("galaz") or "brak"
        tekst = (f"[gemini_lane] Paczka {id_} gotowa ({status}; bramka: {bramka}, poziom: {poziom}, "
                 f"galaz: {galaz}): {pods}. "
                 f"Wynik: _gemini_lane/{pas}/output/{folder}/ (AUTO.json, RAPORT.md, zmiany.patch). "
                 f"Do przegladu przez agenta pasma.")
    else:
        tekst = (f"[gemini_lane] Paczka {id_} gotowa ({status}): {pods}. "
                 f"Wynik: _gemini_lane/{pas}/output/{folder}/ (RAPORT.md, zmiany.patch). "
                 f"Do przegladu przez agenta pasma.")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            tmp = f.name
            json.dump({"id": task, "text": tekst}, f, ensure_ascii=False)
        komenda = [*zaczep["polecenie"], "--json-file", tmp,
                   "--actor", str(zaczep.get("aktor") or "gemini_lane"), "--reason", "gemini_lane odbior"]
        wynik = subprocess.run(
            komenda, cwd=zaczep.get("katalog") or None, capture_output=True,
            stdin=subprocess.DEVNULL, timeout=CLI_TIMEOUT_S, text=True,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError) as e:
        log(f"[{pas}] {folder}: wywolanie zaczepu notatek nieudane: {type(e).__name__}: {e}", "ERROR")
        return False
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
    if wynik.returncode == 0 and re.search(r'"ok"\s*:\s*true', wynik.stdout or ""):
        return True
    log(f"[{pas}] {folder}: zaczep notatek kod {wynik.returncode}: "
        f"{((wynik.stderr or '') + (wynik.stdout or '')).strip()[:300]}", "ERROR")
    return False


# --- przetwarzanie pasa ---

def limit_przejmie_inny(korzen, pas, folder, id_):
    """True dla wyniku `limit`, gdy paczke przejal albo przejmie inny wykonawca (paczka ma GOTOWA
    i znacznik WYKONAWCA_API, pilnuje jej zlec.py albo ktos bedzie dostepny w ciagu max_czekanie_min).
    Wtedy bez wpisu w _nowe.json: agent dostanie wynik wykonawcy, ktory paczke zrobi."""
    id_ = id_ or folder.name.rsplit("_", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", id_):
        return False
    paczka = Path(korzen) / pas / "input" / id_
    if not (paczka / "GOTOWA").is_file():
        return False
    if (paczka / "WYKONAWCA_API").is_file():
        return True
    try:
        import wiadra
        if wiadra.czekajacy(paczka):
            return True                 # zlec.py prowadzi przejscie do kolejnego wykonawcy
        return wiadra.kto_przejmie(Path(korzen), pas, id_) is not None
    except Exception:                   # noqa: BLE001 - przy bledzie oceny powiadamiamy jak dotad
        return False


def przyjmij_wynik(cfg, pas, folder, stan, stan_plik, log, dry_run, auto=None):
    nazwa = folder.name
    id_, status, pods = wczytaj_done(folder / "DONE.json")
    if status == "blad-done":
        log(f"[{pas}] {nazwa}: DONE.json nieczytelny, status blad-done", "WARN")
    if status == "limit" and limit_przejmie_inny(cfg["korzen"], pas, folder, id_):
        log(f"[{pas}] {nazwa}: wynik limit, paczke przejmie inny wykonawca; bez powiadomienia")
        return                          # bez zapisu stanu: gdy nikt jej nie przejmie, kolejny przebieg powiadomi
    task = numer_zadania(id_, nazwa)
    if dry_run:
        log(f"[dry-run][{pas}] odebralbym {nazwa} (status {status}, task {task})")
        return
    if zaczep_notatek(cfg) is None:
        pass                            # zaczep notatek wylaczony (domyslnie): tylko _nowe.json
    elif task is None:
        log(f"[{pas}] {nazwa}: brak numeru zadania w ID, zaczep notatek nie wolany", "WARN")
    elif not wywolaj_zaczep(cfg, pas, nazwa, task, id_ or nazwa, status, pods, log, auto=auto):
        return  # bez zapisu stanu: kolejny przebieg sprobuje znowu
    wpis = {"pas": pas, "folder": nazwa, "task": task, "status": status, "czas": czas()}
    if auto is not None:
        wpis["bramka"] = auto.get("bramka")
        wpis["poziom"] = auto.get("poziom")
        wpis["galaz"] = auto.get("galaz")
    if (folder / "POWIADOMIONY").is_file():
        log(f"[{pas}] {nazwa}: agent powiadomiony przez czekaj.py, bez wpisu w _nowe.json")
    else:
        dopisz_nowe(Path(cfg["korzen"]), wpis, log)
    stan["odebrane"].append(nazwa)
    zapisz_json(stan_plik, stan)
    log(f"[{pas}] odebrano {nazwa} (status {status}, task {task})")


def sprzataj_prace(pas, pas_dir, log, dry_run):
    """Usuwa kopie robocze relaya (<pas>/prace/<ID>), gdy wynik paczki ma DONE.json oraz ODBIOR.md
    albo DONE.json starszy niz 3 dni. Nigdy, gdy ktorys folder wyniku paczki nie ma DONE.json."""
    prace, output = pas_dir / "prace", pas_dir / "output"
    if not prace.is_dir():
        return
    for kopia in sorted(p for p in prace.iterdir() if p.is_dir()):
        wyniki = [d for d in output.glob(kopia.name + "_*") if d.is_dir()] if output.is_dir() else []
        if not wyniki or any(not (d / "DONE.json").is_file() for d in wyniki):
            continue

        def do_usuniecia(d):
            if (d / "ODBIOR.md").is_file():
                return True
            try:
                return time.time() - (d / "DONE.json").stat().st_mtime > PRACE_MAX_S
            except OSError:
                return False

        if not any(do_usuniecia(d) for d in wyniki):
            continue
        if dry_run:
            log(f"[dry-run][{pas}] usunalbym prace/{kopia.name}")
            continue
        try:
            eksport.usun(kopia, pas_dir)
            log(f"[{pas}] usunieto kopie robocza prace/{kopia.name}")
        except Exception as e:
            # plik zablokowany (np. proces modelu): sprobujemy w kolejnym przebiegu
            log(f"[{pas}] nie usunieto prace/{kopia.name}: {type(e).__name__}: {e}", "WARN")


def przetworz_pas(cfg, pas, log, dry_run):
    korzen = Path(cfg["korzen"])
    pas_dir = korzen / pas
    if not pas_dir.is_dir():
        raise FileNotFoundError(f"brak folderu pasa {pas_dir}")
    output = pas_dir / "output"
    stan_plik = pas_dir / "_stan_odbioru.json"
    stan = wczytaj_stan(stan_plik)
    pas_cfg = cfg.get("pasy", {}).get(pas) or {}
    ma_bramke = bool(pas_cfg.get("bramka"))
    pauza_akt = pauza.aktywna(korzen=korzen)

    foldery = (
        sorted(p for p in output.iterdir() if p.is_dir() and not p.name.startswith("_"))
        if output.is_dir() else []
    )
    for folder in foldery:
        nazwa = folder.name
        done_plik = folder / "DONE.json"
        if done_plik.is_file():
            if nazwa not in stan["odebrane"]:
                auto = None
                if ma_bramke:
                    auto_plik = folder / "AUTO.json"
                    if not auto_plik.is_file():
                        if pauza_akt:
                            continue
                        try:
                            wiek_done = time.time() - done_plik.stat().st_mtime
                        except OSError:
                            wiek_done = 0
                        if wiek_done <= AUTO_CZEKAJ_S:
                            continue
                    else:
                        auto = wczytaj_auto(auto_plik)
                przyjmij_wynik(cfg, pas, folder, stan, stan_plik, log, dry_run, auto=auto)
        elif nazwa not in stan["zawieszone"]:
            wiek = time.time() - folder.stat().st_mtime
            if wiek > ZAWIESZENIE_S:
                log(f"[{pas}] {nazwa}: paczka zawieszona ({int(wiek / 3600)} h bez DONE.json)", "WARN")
                if not dry_run:
                    dopisz_nowe(korzen, {"pas": pas, "folder": nazwa,
                                         "task": numer_zadania(nazwa),
                                         "status": "zawieszona", "czas": czas()}, log)
                    stan["zawieszone"].append(nazwa)
                    zapisz_json(stan_plik, stan)

    sprzataj_prace(pas, pas_dir, log, dry_run)

    if not pas_cfg.get("zrodlo"):
        return                          # pas bez repozytorium (paczki dokumentowe): nie ma migawki
    if pauza_akt or pauza.aktywna(korzen=korzen):
        return                          # w czasie pauzy nie odswiezamy migawki repo\ (ciezkie IO)
    # odswiezenie kopii tylko gdy nic nie jest w toku i repo jest czyste
    if eksport.paczki_w_toku(pas_dir):
        return
    if eksport.stan_repo(pas_dir / "repo")[0] in ("brudne", "blad"):
        return
    kod, status = eksport.eksportuj(cfg, pas, dry_run=dry_run)
    if kod not in (0, 3):
        log(f"[{pas}] odswiezenie kopii nieudane: {status} (kod {kod})", "ERROR")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Odbior wynikow z pasow kolejki")
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pas", help="tylko ten pas (relay uruchamia odbior dla swojego pasa)")
    args = ap.parse_args(argv)
    try:
        cfg = wczytaj_config(args.config)
        korzen = Path(cfg["korzen"])
        pasy = list(cfg["pasy"])
        if args.pas:
            if args.pas not in pasy:
                raise KeyError(f"brak pasa {args.pas}")
            pasy = [args.pas]
    except (OSError, ValueError, KeyError) as e:
        wypisz(f"zla konfiguracja {args.config}: {e}")
        return 2

    log = Dziennik(korzen / "_logi" / "odbior.log", args.dry_run)
    blokada = korzen / "_logi" / "odbior.lock"
    if not args.dry_run and not zajmij_blokade(blokada, log):
        log("inny przebieg trwa (blokada), koncze")
        return 0
    blad = False
    try:
        for pas in pasy:
            try:
                przetworz_pas(cfg, pas, log, args.dry_run)
            except Exception as e:
                blad = True
                log(f"[{pas}] blad pasa: {type(e).__name__}: {e} "
                    f"{traceback.format_exc(limit=3)}", "ERROR")
    finally:
        if not args.dry_run:
            zwolnij_blokade(blokada)
    if not args.dry_run:
        try:
            wyczysc_odebrane(korzen, log)
        except Exception as e:
            log(f"czyszczenie _nowe.json nieudane: {type(e).__name__}: {e}", "WARN")
        try:                            # podsumowanie korzystania z kolejki (_logi/uzycie.md)
            import uzycie
            uzycie.zapisz(cfg["korzen"])
        except Exception as e:
            log(f"podsumowanie uzycia nieudane: {type(e).__name__}: {e}", "WARN")
    return 1 if blad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        wypisz(traceback.format_exc())
        sys.exit(1)
