"""Eksport migawki repozytorium (bez historii git) do folderu pasa kolejki.

Uzycie: python -I eksport.py --config pasy.json --pas agent_0001 [--dry-run]

Kody wyjscia:
  0 - sukces lub "aktualna" (takze --dry-run)
  1 - blad ogolny (git, system plikow)
  2 - zla konfiguracja
  3 - odmowa (paczka w toku albo brudne repo)
  4 - wykryto pliki o nazwach sekretow
  5 - nie udalo sie podmienic repo (plik zablokowany)

Skrypt ma dzialac pod pythonw.exe, wiec wszystko wazne trafia do pliku logu,
a print jest tylko dodatkiem.
"""
import argparse
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# pod Harmonogramem zadan nie moze migac okno konsoli
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

WZORCE_SEKRETOW = [
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", ".dev.vars",
    "credentials*", "*secret*", "*token*.json",
]
NAZWY_SEKRETOW = {"config.json", "app.config.json"}
WYJATEK_SEKRETU = "*.example.json"
FORMAT_BAZY = 2  # 2 = archiwum z core.autocrlf=false


def wypisz(tekst):
    """print bezpieczny pod pythonw (stdout bywa None lub nie znosi znakow)."""
    try:
        if sys.stdout is not None:
            print(tekst, flush=True)
    except Exception:
        pass


class Dziennik:
    """Log do pliku: jedna linia na zdarzenie, z czasem. W dry-run tylko stdout."""

    def __init__(self, plik, dry_run=False):
        self.plik = Path(plik)
        self.dry_run = dry_run

    def __call__(self, tekst, poziom="INFO"):
        linia = f"{datetime.now().isoformat(timespec='seconds')} [{poziom}] {tekst}"
        linia = linia.replace("\r", " ").replace("\n", " | ")
        if not self.dry_run:
            try:
                self.plik.parent.mkdir(parents=True, exist_ok=True)
                with open(self.plik, "a", encoding="utf-8") as f:
                    f.write(linia + "\n")
            except OSError:
                pass
        wypisz(linia)


def wczytaj_config(sciezka):
    """Wczytuje pasy.json; brak klucza `korzen` = katalog kolejki z ustawien (KOLEJKA_KORZEN albo repo)."""
    with open(sciezka, encoding="utf-8-sig") as f:
        dane = json.load(f)
    if isinstance(dane, dict) and not dane.get("korzen"):
        import ustawienia
        dane["korzen"] = str(ustawienia.KORZEN)
    return dane


def zapisz_json(sciezka, dane):
    """Zapis atomowy: plik tymczasowy obok, potem os.replace."""
    sciezka = Path(sciezka)
    tmp = sciezka.with_name(f"{sciezka.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dane, f, ensure_ascii=False, indent=2)
    for proba in range(5):
        try:
            os.replace(tmp, sciezka)
            return
        except PermissionError:
            # Windows: docelowy plik chwilowo otwarty przez inny proces
            if proba == 4:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.2)


def git(*args, timeout=300):
    """Uruchamia git lokalnie; zwraca CompletedProcess (tekst utf-8)."""
    return subprocess.run(
        ["git", *map(str, args)],
        capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
        text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW,
    )


def git_ok(*args, timeout=300):
    wynik = git(*args, timeout=timeout)
    if wynik.returncode != 0:
        raise RuntimeError(f"git {' '.join(map(str, args[:3]))} -> kod {wynik.returncode}: "
                           f"{(wynik.stderr or wynik.stdout).strip()[:300]}")
    return wynik.stdout.strip()


def wewnatrz(sciezka, baza):
    """Czy sciezka lezy scisle wewnatrz folderu baza (po rozwiazaniu linkow)."""
    try:
        s = os.path.realpath(sciezka)
        b = os.path.realpath(baza)
        return s != b and os.path.commonpath([s, b]) == b
    except ValueError:
        return False


def _chmod_i_ponow(func, sciezka, _exc):
    # .git\objects ma pliki tylko do odczytu; zdejmij atrybut i ponow
    os.chmod(sciezka, stat.S_IWRITE)
    func(sciezka)


def usun(sciezka, pas_dir):
    """Usuwa plik lub drzewo, ale tylko wewnatrz folderu pasa."""
    if getattr(os.path, "isjunction", lambda _p: False)(sciezka):
        # junction: usuwamy samo dowiazanie, nigdy cel (realpath wskazalby cel poza pasem)
        if not wewnatrz(os.path.dirname(os.path.abspath(sciezka)), pas_dir) and \
                os.path.realpath(os.path.dirname(os.path.abspath(sciezka))) != os.path.realpath(pas_dir):
            raise ValueError(f"odmowa usuniecia poza folderem pasa: {sciezka}")
        os.rmdir(sciezka)
        return
    if not wewnatrz(sciezka, pas_dir):
        raise ValueError(f"odmowa usuniecia poza folderem pasa: {sciezka}")
    if os.path.isdir(sciezka) and not os.path.islink(sciezka):
        shutil.rmtree(sciezka, onexc=_chmod_i_ponow)
    elif os.path.lexists(sciezka):
        try:
            os.remove(sciezka)
        except PermissionError:
            os.chmod(sciezka, stat.S_IWRITE)
            os.remove(sciezka)


def jest_sekretem(sciezka_posix):
    nazwa = PurePosixPath(sciezka_posix).name.lower()
    if fnmatch.fnmatchcase(nazwa, WYJATEK_SEKRETU):
        return False
    if nazwa in NAZWY_SEKRETOW:
        return True
    return any(fnmatch.fnmatchcase(nazwa, w) for w in WZORCE_SEKRETOW)


def paczki_w_toku(pas_dir):
    """Foldery w output bez DONE.json."""
    output = Path(pas_dir) / "output"
    if not output.is_dir():
        return []
    return sorted(p for p in output.iterdir()
                  if p.is_dir() and not (p / "DONE.json").is_file())


def stan_repo(repo):
    """('brak'|'czyste'|'brudne'|'blad', opis). Brak .git traktujemy jak blad."""
    repo = Path(repo)
    if not repo.exists():
        return "brak", ""
    if not (repo / ".git").exists():
        return "blad", "repo bez katalogu .git"
    wynik = git("-C", repo, "status", "--porcelain")
    if wynik.returncode != 0:
        return "blad", f"git status -> kod {wynik.returncode}"
    if wynik.stdout.strip():
        return "brudne", f"{len(wynik.stdout.splitlines())} zmian"
    return "czyste", ""


def rozpakuj(plik_tar, cel, wyklucz):
    """Rozpakowuje tar do cel. Zwraca (lista_plikow_posix, lista_sekretow).

    Pomija wykluczone prefiksy, wpisy z '..' lub sciezka bezwzgledna oraz
    linki. Pliki o nazwach sekretow nie sa w ogole zapisywane.
    """
    cel = Path(cel)
    cel.mkdir(parents=True, exist_ok=True)
    pliki, sekrety = [], []
    with tarfile.open(plik_tar) as tf:
        for m in tf:
            norm = m.name.replace("\\", "/")
            czesci = norm.split("/")
            if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or ".." in czesci:
                wypisz(f"pominieto niebezpieczny wpis tar: {m.name!r}")
                continue
            czesci = [c for c in czesci if c not in ("", ".")]
            if not czesci:
                continue
            rel = "/".join(czesci)
            porownanie = rel + "/" if m.isdir() else rel
            if any(porownanie.startswith(w) for w in wyklucz):
                continue
            docelowy = cel.joinpath(*czesci)
            if not wewnatrz(docelowy, cel):
                continue
            if m.isdir():
                docelowy.mkdir(parents=True, exist_ok=True)
            elif m.isreg():
                if jest_sekretem(rel):
                    sekrety.append(rel)
                    continue
                docelowy.parent.mkdir(parents=True, exist_ok=True)
                with tf.extractfile(m) as src, open(docelowy, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                pliki.append(rel)
            # linki i pliki specjalne pomijamy
    return pliki, sekrety


def podmien(pas_dir, log, moduly=()):
    """repo -> repo.stare, repo.nowe -> repo, kasuje repo.stare. False = kod 5.

    moduly (np. node_modules) przenosi ze starej kopii do nowej zamiast je kasowac;
    zgodnosc z package-lock sprawdza potem zapewnij_moduly."""
    repo, nowe, stare = (Path(pas_dir) / n for n in ("repo", "repo.nowe", "repo.stare"))
    if os.path.lexists(stare):
        usun(stare, pas_dir)
    mialo_repo = repo.exists()
    try:
        if mialo_repo:
            os.rename(repo, stare)
        try:
            os.rename(nowe, repo)
        except OSError:
            if mialo_repo and stare.exists() and not repo.exists():
                os.rename(stare, repo)
            raise
    except OSError as e:
        log(f"podmiana repo nieudana (plik zablokowany?): {e}; zostaje stare repo", "ERROR")
        try:
            usun(nowe, pas_dir)
        except Exception as e2:
            log(f"nie udalo sie usunac repo.nowe: {e2}", "WARN")
        return False
    for m in moduly:
        src, dst = stare / m, repo / m
        if src.is_dir() and not os.path.lexists(dst) and dst.parent.is_dir():
            try:
                os.rename(src, dst)
            except OSError as e:
                log(f"nie przeniesiono {m} do nowej kopii (zostanie skopiowany od nowa): {e}", "WARN")
    if os.path.lexists(stare):
        try:
            usun(stare, pas_dir)
        except Exception as e:
            log(f"nie udalo sie usunac repo.stare (zostanie przy nastepnym eksporcie): {e}", "WARN")
    return True


def _commit(repo, komunikat):
    # -f: migawka ma byc kompletna, nawet gdy .gitignore dopasowuje sledzone pliki
    git_ok("-C", repo, "add", "-A", "-f")
    git_ok("-C", repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty",
           "--no-verify", "-m", komunikat)


def _zbuduj_repo(nowe, hash_, komunikat=None):
    git_ok("-C", nowe, "init", "-q")
    git_ok("-C", nowe, "config", "user.name", "gemini_lane")
    git_ok("-C", nowe, "config", "user.email", "gemini-lane@localhost")
    git_ok("-C", nowe, "config", "core.autocrlf", "false")
    _commit(nowe, komunikat or f"baza {hash_}")


def zbuduj_migawke(zrodlo, hash_, cel, wyklucz, pas_dir, porownaj=None):
    """Migawka commitu hash_ w folderze cel: git archive (core.autocrlf=false), rozpakuj z wykluczeniami
    i kontrola nazw sekretow, git init + commit. Z porownaj: najpierw commit migawki porownaj, potem
    hash_ (zmiany: git diff HEAD~1 HEAD). Zwraca (pliki, sekrety); przy sekretach cel jest usuniety.
    Blad git: wyjatek, cel usuniety. cel musi lezec wewnatrz pas_dir."""
    cel = Path(cel)
    tmp_tar = cel.with_name(cel.name + ".tar.tmp")
    cel.parent.mkdir(parents=True, exist_ok=True)
    try:
        pliki = []
        commity = [porownaj, hash_] if porownaj else [hash_]
        for i, h in enumerate(commity):
            if i:
                # drugi commit: drzewo od nowa (pliki usuniete w bazie maja zniknac), historia zostaje
                for p in cel.iterdir():
                    if p.name != ".git":
                        usun(p, pas_dir)
            # core.autocrlf=false: pliki jak w obiektach git (bez LF->CRLF), wiec bloby kopii = bloby zrodla
            # i patch od Gemini wchodzi przez `git apply --3way`
            git_ok("-c", "core.autocrlf=false", "-C", zrodlo, "archive", "--format=tar",
                   f"--output={tmp_tar}", h)
            pliki, sekrety = rozpakuj(tmp_tar, cel, wyklucz)
            if sekrety:
                usun(cel, pas_dir)
                return pliki, sekrety
            if i == 0:
                _zbuduj_repo(cel, h, f"porownaj {h}" if porownaj else f"baza {h}")
            else:
                _commit(cel, f"baza {h}")
        return pliki, []
    except BaseException:
        if os.path.lexists(cel):
            try:
                usun(cel, pas_dir)
            except Exception:
                pass
        raise
    finally:
        if os.path.lexists(tmp_tar):
            try:
                usun(tmp_tar, pas_dir)
            except Exception:
                pass


# --- testy w kolejce: node_modules w kopii + wzorzec bledow ---
ZNACZNIK_MODULOW = ".gemini_lane_moduly.json"
KATALOGI_CACHE = [".astro", ".cache", ".vite", ".next", ".parcel-cache", ".turbo"]
NISKI_PRIORYTET = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
TESTY_BAZA = "TESTY_BAZA"
TRWA_MAX_S = 3600


def sha_pliku(sciezka):
    import hashlib
    try:
        # bez CR: kopia robocza na Windows (autocrlf) ma CRLF, a migawka LF
        return hashlib.sha1(Path(sciezka).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    except OSError:
        return None


def _usun_pominiete(katalog, pomin):
    """Usuwa istniejace katalogi z pomin wewnatrz dst (robocopy /MIR /XD ich nie kasuje)."""
    if not pomin or not os.path.isdir(katalog):
        return
    if os.name == "nt":
        zbior = {n.lower() for n in pomin}
        pasuje = lambda nazwa: nazwa.lower() in zbior  # noqa: E731
    else:
        zbior = set(pomin)
        pasuje = lambda nazwa: nazwa in zbior  # noqa: E731
    jest_junction = getattr(os.path, "isjunction", lambda _p: False)
    for rodzic, dirs, _pliki in os.walk(katalog, topdown=True):
        do_usuniecia = [d for d in dirs if pasuje(d)]
        for d in do_usuniecia:
            dirs.remove(d)
            sciezka = os.path.join(rodzic, d)
            if os.path.islink(sciezka) or jest_junction(sciezka):
                os.rmdir(sciezka) if os.path.isdir(sciezka) else os.unlink(sciezka)
            else:
                shutil.rmtree(sciezka, onexc=_chmod_i_ponow)


def kopiuj_drzewo(src, dst, pomin=None):
    """Kopia (nie link): model nie moze przez nia zmienic zrodla. /MIR: lustro (zbedne pliki w dst znikaja),
    a przerwana kopia (np. limit czasu biegu sidecara) dokancza sie w nastepnym biegu bez kopiowania od nowa.
    pomin: opcjonalna lista nazw katalogow pomijanych na kazdym poziomie."""
    nazwy_pomin = [str(n) for n in (pomin or ()) if n]
    if os.name == "nt" and shutil.which("robocopy"):
        if nazwy_pomin and os.path.isdir(dst):
            _usun_pominiete(dst, nazwy_pomin)
        cmd = ["robocopy", str(src), str(dst), "/MIR", "/SL", "/XJ", "/NFL", "/NDL", "/NJH",
               "/NJS", "/NP", "/MT:8", "/R:1", "/W:1"]
        if nazwy_pomin:
            cmd += ["/XD", *nazwy_pomin]
        r = subprocess.run(cmd,
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=1800,
                           creationflags=NO_WINDOW | NISKI_PRIORYTET)
        if r.returncode >= 8:
            raise OSError(f"robocopy {src} -> kod {r.returncode}")
    else:
        if os.path.isdir(dst):
            shutil.rmtree(dst, onexc=_chmod_i_ponow)
        ignore = shutil.ignore_patterns(*nazwy_pomin) if nazwy_pomin else None
        shutil.copytree(src, dst, symlinks=True, ignore=ignore)


def zrodla_modulow(zrodlo):
    """Repo zrodlowe i jego worktree (`git worktree list`): tam szukamy modulow zgodnych z lockiem bazy
    (np. node_modules z Next 16 w worktree galezi, ktorej jeszcze nie ma w main)."""
    wynik = [Path(zrodlo)]
    r = git("-C", zrodlo, "worktree", "list", "--porcelain")
    if r.returncode == 0:
        for linia in r.stdout.splitlines():
            if linia.startswith("worktree "):
                p = Path(linia[len("worktree "):].strip())
                if p not in wynik:
                    wynik.append(p)
    return wynik


def moduly_zgodne(nm, lock):
    """Czy zaleznosci projektu (dependencies + devDependencies z package-lock) sa zainstalowane w nm
    w wersjach z locka. Chroni przed node_modules nieodswiezonymi po zmianie locka."""
    try:
        pakiety = json.loads(Path(lock).read_text(encoding="utf-8")).get("packages") or {}
        korzen = pakiety.get("") or {}
        nazwy = list(korzen.get("dependencies") or {}) + list(korzen.get("devDependencies") or {})
    except (OSError, ValueError, AttributeError):
        return False
    for n in nazwy:
        oczek = (pakiety.get(f"node_modules/{n}") or {}).get("version")
        if not oczek:
            continue                    # np. pakiet z linku lokalnego
        try:
            zainst = json.loads((Path(nm) / n / "package.json").read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError):
            return False
        if zainst != oczek:
            return False
    return True


def znajdz_moduly(zrodlo, m, sha):
    """Pierwszy folder `m` (repo zrodlowe albo worktree) z package-lock o tym samym sha i zgodna instalacja.
    Linki (junction, symlink) pomijamy: moga wskazywac moduly innego locka."""
    jest_junction = getattr(os.path, "isjunction", lambda _p: False)
    for kat in zrodla_modulow(zrodlo):
        src = kat / m
        if not src.is_dir() or src.is_symlink() or jest_junction(src):
            continue
        lock = src.parent / "package-lock.json"
        if sha_pliku(lock) == sha and moduly_zgodne(src, lock):
            return src
    return None


def zapewnij_moduly(pas, pas_dir, log, nazwa_pas, repo=None):
    """Kopia modulow (np. node_modules) zgodna z package-lock migawki. Zwraca {modul: stan}.
    repo: migawka (domyslnie <pas>/repo; relay: kopia robocza paczki w <pas>/prace/<ID>/repo)."""
    repo, zrodlo = Path(repo) if repo else Path(pas_dir) / "repo", Path(pas["zrodlo"])
    stany = {}
    for m in pas.get("moduly", []):
        cel = repo / m
        sha = sha_pliku(cel.parent / "package-lock.json")
        try:
            znak = json.loads((cel / ZNACZNIK_MODULOW).read_text(encoding="utf-8"))
            obecny = znak.get("lock_sha")
            obecne_pomin = znak.get("pomin")
        except (OSError, ValueError, AttributeError):
            obecny, obecne_pomin = None, None
        if sha and obecny == sha and obecne_pomin == list(KATALOGI_CACHE) and cel.is_dir():
            stany[m] = "ok"
            continue
        if git("-C", repo, "check-ignore", "-q", f"{m}/{ZNACZNIK_MODULOW}").returncode != 0:
            # bez wpisu w .gitignore `git add -A` modelu wrzucilby moduly do patcha
            log(f"[{nazwa_pas}] {m}: nie jest w .gitignore migawki; nie kopiuje", "WARN")
            stany[m] = "brak"
            continue
        src = znajdz_moduly(zrodlo, m, sha) if sha else None
        if src is None:
            if os.path.lexists(cel):
                usun(cel, pas_dir)
            log(f"[{nazwa_pas}] {m}: w zrodle ani w jego worktree brak kopii zgodnej z package-lock migawki; "
                f"testy bez tego modulu", "WARN")
            stany[m] = "brak"
            continue
        if os.path.lexists(cel) and (os.path.islink(cel) or getattr(os.path, "isjunction", lambda _p: False)(cel)):
            usun(cel, pas_dir)          # link zamieniamy na kopie; /MIR do linku pisalby w jego cel
        kopiuj_drzewo(src, cel, pomin=KATALOGI_CACHE)  # /MIR bez katalogow cache (ochrona wykluczonych plikow)
        zapisz_json(cel / ZNACZNIK_MODULOW, {"lock_sha": sha, "z": str(src), "pomin": list(KATALOGI_CACHE),
                                             "czas": datetime.now().isoformat(timespec="seconds")})
        log(f"[{nazwa_pas}] {m}: skopiowano z {src}")
        stany[m] = "skopiowano"
    return stany


def folder_wzorca(pas_dir, hash_):
    """<pas>/TESTY_BAZA/<hash>: wzorzec bledow testow jednego commitu (wspolny dla migawki main i kopii paczek)."""
    return Path(pas_dir) / TESTY_BAZA / hash_


def trwa_wzorzec(pas_dir, hash_):
    """Czy liczy sie wzorzec bledow testow dla hasha (relay wtedy nie zaczyna rozmowy z ta baza)."""
    znacznik = folder_wzorca(pas_dir, hash_) / "_trwa"
    try:
        return time.time() - znacznik.stat().st_mtime < TRWA_MAX_S
    except OSError:
        return False


def wzorzec_testow(pas, pas_dir, repo, hash_, log, nazwa_pas, ponow_nieudany=True):
    """Wzorzec bledow testow dla hasha, liczony raz (w tle, na czystej migawce repo).
    Zwraca 'brak' (pas bez testow), 'gotowy', 'nieudany', 'trwa' albo 'uruchomiony'.
    ponow_nieudany: nieudany wzorzec (albo przeterminowany _trwa) liczy sie ponownie najwyzej co 6 h;
    relay daje False: nieudany wzorzec nie blokuje startu i nie jest ponawiany przy paczce."""
    if not (pas.get("testy") or {}).get("katalog"):   # wzorzec tylko dla pasow z testy.katalog
        return "brak"
    if trwa_wzorzec(pas_dir, hash_):
        return "trwa"
    folder = folder_wzorca(pas_dir, hash_)
    try:
        stan = json.loads((folder / "stan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stan = None
    if stan is not None and stan.get("ok"):
        return "gotowy"
    if not ponow_nieudany and (stan is not None or (folder / "_trwa").exists()):
        return "nieudany"
    if stan is not None:
        try:
            wiek = time.time() - (folder / "stan.json").stat().st_mtime
        except OSError:
            wiek = 0
        if wiek < 6 * 3600:
            return "nieudany"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "_trwa").write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    exe = Path(sys.executable)
    if (exe.parent / "pythonw.exe").is_file():
        exe = exe.parent / "pythonw.exe"
    cmd = [str(exe), "-I", str(Path(__file__).with_name("testy_baza.py")),
           "--repo", str(repo), "--wynik", str(folder),
           "--katalog", pas["testy"].get("katalog", "."), "--hash", hash_]
    uruchom_w_tle(cmd)
    log(f"[{nazwa_pas}] wzorzec bledow testow liczy sie w tle ({hash_[:10]}, {repo})")
    return "uruchomiony"


def przygotuj_testy(pas, pas_dir, log, nazwa_pas, hash_):
    """Moduly + (w tle) wzorzec bledow dla migawki main. Bledy tylko do logu, eksport nie pada."""
    if not pas.get("moduly"):
        return
    try:
        stany = zapewnij_moduly(pas, pas_dir, log, nazwa_pas)
        if "brak" in stany.values():
            return
        wzorzec_testow(pas, pas_dir, Path(pas_dir) / "repo", hash_, log, nazwa_pas)
    except Exception as e:
        log(f"[{nazwa_pas}] testy: {type(e).__name__}: {e}", "WARN")


def uruchom_w_tle(cmd):
    """Proces odlaczony, bez okna, z nizszym priorytetem (nie czeka na niego odbior.py)."""
    flagi = NO_WINDOW | NISKI_PRIORYTET | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        subprocess.Popen(cmd, creationflags=flagi | 0x01000000, **kw)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(cmd, creationflags=flagi, **kw)


def eksportuj(cfg, nazwa_pas, dry_run=False, log=None):
    """Glowna logika eksportu. Zwraca (kod, status)."""
    korzen = Path(cfg["korzen"])
    pas_dir = korzen / nazwa_pas
    if log is None:
        log = Dziennik(korzen / "_logi" / "eksport.log", dry_run)
    try:
        pas = cfg["pasy"][nazwa_pas]
        zrodlo, galaz = pas["zrodlo"], pas["galaz"]
        wyklucz = list(pas.get("wyklucz", []))
    except KeyError as e:
        log(f"[{nazwa_pas}] zla konfiguracja, brak klucza {e}", "ERROR")
        return 2, "blad-konfiguracji"

    repo, nowe = pas_dir / "repo", pas_dir / "repo.nowe"

    # 1. odmowy
    w_toku = paczki_w_toku(pas_dir)
    if w_toku:
        log(f"[{nazwa_pas}] odmowa: paczka w toku ({', '.join(p.name for p in w_toku)})", "WARN")
        return 3, "odmowa"
    stan, opis = stan_repo(repo)
    if stan in ("brudne", "blad"):
        log(f"[{nazwa_pas}] odmowa: repo {stan} ({opis})", "WARN")
        return 3, "odmowa"

    try:
        # 2. czy cos sie zmienilo
        hash_ = git_ok("-C", zrodlo, "rev-parse", galaz)
        baza = {}
        try:
            baza = wczytaj_config(pas_dir / "BAZA.json")
        except (OSError, ValueError):
            pass
        # format 2: migawka bez konwersji LF->CRLF; starsze kopie odswiezamy raz, mimo tego samego hasha
        if stan == "czyste" and baza.get("hash") == hash_ and baza.get("format") == FORMAT_BAZY:
            log(f"[{nazwa_pas}] aktualna ({hash_[:10]})")
            if not dry_run:
                przygotuj_testy(pas, pas_dir, log, nazwa_pas, hash_)
            return 0, "aktualna"

        if dry_run:
            log(f"[dry-run][{nazwa_pas}] wyeksportowalbym {galaz}@{hash_[:10]} z {zrodlo}, "
                f"wykluczone: {wyklucz}, podmiana repo")
            return 0, "dry-run"

        # 3-6. eksport
        pas_dir.mkdir(parents=True, exist_ok=True)
        for sciezka in (nowe, pas_dir / "_eksport.tar.tmp", pas_dir / "repo.nowe.tar.tmp"):
            if os.path.lexists(sciezka):
                usun(sciezka, pas_dir)
        pliki, sekrety = zbuduj_migawke(zrodlo, hash_, nowe, wyklucz, pas_dir)
        if sekrety:
            log(f"[{nazwa_pas}] SEKRETY w zrodle, eksport przerwany: {', '.join(sekrety)}", "ERROR")
            return 4, "sekrety"

        if not podmien(pas_dir, log, pas.get("moduly", [])):
            return 5, "blokada"

        # 7. BAZA.json
        zapisz_json(pas_dir / "BAZA.json", {
            "hash": hash_,
            "galaz": galaz,
            "zrodlo": str(zrodlo),
            "data_eksportu": datetime.now().isoformat(timespec="seconds"),
            "wykluczone": wyklucz,
            "plikow": len(pliki),
            "format": FORMAT_BAZY,
        })
        log(f"[{nazwa_pas}] wyeksportowano {galaz}@{hash_[:10]}: {len(pliki)} plikow")
        przygotuj_testy(pas, pas_dir, log, nazwa_pas, hash_)
        return 0, "wyeksportowano"
    except Exception as e:
        log(f"[{nazwa_pas}] blad eksportu: {type(e).__name__}: {e}", "ERROR")
        return 1, "blad"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Eksport kopii repo do pasa kolejki")
    ap.add_argument("--config", required=True)
    ap.add_argument("--pas", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        cfg = wczytaj_config(args.config)
        cfg["korzen"]
    except (OSError, ValueError, KeyError) as e:
        wypisz(f"zla konfiguracja {args.config}: {e}")
        return 2
    kod, status = eksportuj(cfg, args.pas, dry_run=args.dry_run)
    wypisz(f"wynik: {status} (kod {kod})")
    return kod


if __name__ == "__main__":
    sys.exit(main())
