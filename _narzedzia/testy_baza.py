"""Wzorzec bledow testow dla migawki repo pasa kolejki.

Uruchamia go w tle eksport.py (migawka main w <pas>/repo) albo relay (kopia robocza paczki
w <pas>/prace/<ID>/repo, przed startem rozmowy). Migawka nie ma czesci modulow (wykluczenia
z pasy.json), wiec czesc bledow tsc i testow jest "z urodzenia". Model w Antigravity
porownuje swoje wyniki z tym wzorcem i liczy tylko nowe bledy. Wzorzec liczy sie raz na hash.

Uzycie: pythonw -I testy_baza.py --repo <migawka> --wynik <pas>/TESTY_BAZA/<hash> --katalog web --hash <commit>
        (zgodnie wstecz: --pas-dir <pas> = --repo <pas>/repo --wynik <pas>/TESTY_BAZA/<hash>)

Wynik w folderze --wynik:
  stan.json    - hash migawki, czas, liczby bledow
  tsc.txt      - bledy `tsc --noEmit` (bez numerow linii, posortowane)
  vitest.json  - pliki testow i testy, ktore padaja na migawce
  _trwa        - znacznik "liczy sie" (tworzy eksport.py/relay, kasuje ten skrypt)
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RE_TSC = re.compile(r"^(?P<plik>[^\s(][^(]*)\(\d+,\d+\): error (?P<kod>TS\d+): (?P<tekst>.*)$")


def zapisz_json(sciezka, dane):
    tmp = Path(f"{sciezka}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(dane, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, sciezka)


def uruchom(cmd, cwd, timeout):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                          text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)


def bledy_tsc(wyjscie):
    """Linie 'plik: TSxxxx: tekst' bez pozycji, zeby przesuniecie linii nie dawalo 'nowych' bledow."""
    wynik = set()
    for linia in wyjscie.splitlines():
        m = RE_TSC.match(linia.strip())
        if m:
            wynik.add(f"{m['plik'].strip().replace(os.sep, '/')}: {m['kod']}: {m['tekst'].strip()}")
    return sorted(wynik)


def bledy_vitest(raport, katalog):
    pliki, testy = [], []
    for t in raport.get("testResults", []):
        sciezka = os.path.relpath(t.get("name", ""), katalog).replace(os.sep, "/")
        if t.get("status") != "passed":
            pliki.append(sciezka)
        for a in t.get("assertionResults", []):
            if a.get("status") == "failed":
                testy.append({"plik": sciezka, "test": a.get("fullName") or a.get("title")})
    return sorted(set(pliki)), testy


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--wynik")
    ap.add_argument("--pas-dir")
    ap.add_argument("--katalog", default=".")
    ap.add_argument("--hash", required=True)
    a = ap.parse_args(argv)
    if a.repo and a.wynik:
        repo, folder = Path(a.repo), Path(a.wynik)
    elif a.pas_dir:
        repo, folder = Path(a.pas_dir) / "repo", Path(a.pas_dir) / "TESTY_BAZA" / a.hash
    else:
        ap.error("podaj --repo i --wynik (albo --pas-dir)")
    folder.mkdir(parents=True, exist_ok=True)
    katalog = (repo / a.katalog).resolve()
    npx = shutil.which("npx") or "npx"
    start = time.time()
    stan = {"hash": a.hash, "katalog": a.katalog, "repo": str(repo),
            "start": datetime.now().isoformat(timespec="seconds")}
    try:
        r = uruchom([npx, "--no-install", "tsc", "--noEmit", "--pretty", "false"], katalog, 1200)
        tsc = bledy_tsc(r.stdout + "\n" + r.stderr)
        (folder / "tsc.txt").write_text("\n".join(tsc) + ("\n" if tsc else ""), encoding="utf-8")
        stan["tsc_bledow"] = len(tsc)

        plik_json = folder / "_vitest_surowy.json"
        r = uruchom([npx, "--no-install", "vitest", "run", "--reporter=json", f"--outputFile={plik_json}"],
                    katalog, 2400)
        raport = json.loads(plik_json.read_text(encoding="utf-8"))
        pliki, testy = bledy_vitest(raport, katalog)
        zapisz_json(folder / "vitest.json", {"pliki_bledne": pliki, "testy_bledne": testy})
        stan["vitest"] = {"plikow": raport.get("numTotalTestSuites"), "plikow_blednych": len(pliki),
                          "testow": raport.get("numTotalTests"), "testow_blednych": len(testy)}
        plik_json.unlink(missing_ok=True)

        st = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        stan["repo_czyste_po"] = not st.stdout.strip()
        stan["ok"] = True
    except Exception as e:
        stan["ok"] = False
        stan["blad"] = f"{type(e).__name__}: {e}"[:500]
    stan["czas_s"] = round(time.time() - start)
    zapisz_json(folder / "stan.json", stan)
    (folder / "_trwa").unlink(missing_ok=True)
    return 0 if stan["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
