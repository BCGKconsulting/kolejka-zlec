"""Testy eksport.py i odbior.py. Wszystko w katalogach tymczasowych, dane syntetyczne."""
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import eksport  # noqa: E402
import odbior  # noqa: E402
import okna_pul  # noqa: E402
import relay_antigravity as relay  # noqa: E402

FAKE_CLI = '''\
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
zawartosc = None
if "--json-file" in args:
    with open(args[args.index("--json-file") + 1], encoding="utf-8") as f:
        zawartosc = json.load(f)
with open(os.path.join(here, "wywolania.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": args, "json": zawartosc, "cwd": os.getcwd()},
                       ensure_ascii=False) + "\\n")
if os.path.exists(os.path.join(here, "blad.flag")):
    print(json.dumps({"ok": False}))
    sys.exit(1)
print(json.dumps({"ok": True}))
'''


def _chmod(func, sciezka, _exc):
    os.chmod(sciezka, stat.S_IWRITE)
    func(sciezka)


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def zapisz(sciezka, tekst="x\n"):
    sciezka = Path(sciezka)
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    sciezka.write_text(tekst, encoding="utf-8")


def commit(zrodlo, komunikat):
    git("add", "-A", cwd=zrodlo)
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", komunikat, cwd=zrodlo)
    return git("rev-parse", "main", cwd=zrodlo)


def migawka(katalog):
    """Zbior (sciezka, rozmiar) wszystkich plikow i folderow - do porownan."""
    wynik = set()
    for rodzic, dirs, pliki in os.walk(katalog):
        for n in dirs:
            wynik.add((os.path.relpath(os.path.join(rodzic, n), katalog), None))
        for n in pliki:
            p = os.path.join(rodzic, n)
            wynik.add((os.path.relpath(p, katalog), os.path.getsize(p)))
    return wynik


# Wiersze pol z _szablon/PACZKA.md: zapas dla kopii roboczej samych _narzedzia (bez folderu _szablon obok)
SZABLON_PACZKI_POLA = (
    "- **Model:** — (zostaw „—”: kolejka bierze model domyślny, najpierw Claude Sonnet, przy limicie Gemini; "
    "wpisz model tylko celowo, np. neon-high, opus-high; zasady w README)\n"
    "- **Typ:** kod (domyślnie w pasie z repozytorium; `recenzja` = model nie zmienia kodu, tylko oddaje tabelę "
    "uwag w `RAPORT.md`; `dokument` = praca bez repozytorium (analiza, research, szkic), dozwolona w każdym pasie "
    "i domyślna w pasie bez repozytorium; przy `dokument` pola Baza i Porownaj usuń)\n"
    "- **Baza:** — (opcjonalnie: hash commita, pełny lub skrócony, albo znacznik w repo źródłowym; „—” = czubek "
    "`main` w chwili startu; nazwy gałęzi relay odrzuca)\n"
    "- **Porownaj:** — (opcjonalnie, zwykle przy recenzji: hash albo znacznik „przed”; model widzi zmiany przez "
    "`git diff HEAD~1 HEAD`)\n"
)


def szablon_paczki():
    """Tresc _szablon/PACZKA.md; gdy folderu _szablon nie ma obok _narzedzia - jego wiersze pol."""
    try:
        return (KOD.parent / "_szablon" / "PACZKA.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        return "# Paczka <ID> (np. ZAD-970)\n\n" + SZABLON_PACZKI_POLA


class BazaTestu(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pas_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, onexc=_chmod)
        self.zrodlo = self.tmp / "zrodlo"
        self.zrodlo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.zrodlo)
        git("config", "user.name", "test", cwd=self.zrodlo)
        git("config", "user.email", "test@localhost", cwd=self.zrodlo)
        zapisz(self.zrodlo / "README.md", "readme\n")
        zapisz(self.zrodlo / "src" / "app.py", "print('app')\n")
        zapisz(self.zrodlo / "src" / "pkg" / "mod.py", "X = 1\n")
        zapisz(self.zrodlo / "jobs" / "bank" / "x.py", "tajne\n")
        zapisz(self.zrodlo / "jobs" / "inne" / "y.py", "Y = 2\n")
        zapisz(self.zrodlo / "config.example.json", "{}\n")
        self.hash1 = commit(self.zrodlo, "pierwszy")

        self.korzen = self.tmp / "korzen"
        self.pas = self.korzen / "pas_kod"
        (self.pas / "output").mkdir(parents=True)
        (self.pas / "input").mkdir()
        self.cwd_cli = self.tmp / "cwd"
        self.cwd_cli.mkdir()
        self.fake = self.tmp / "fake" / "fake_cli.py"
        zapisz(self.fake, FAKE_CLI)
        self.cfg = {
            "korzen": str(self.korzen),
            "zaczep_notatek": {"polecenie": [sys.executable, str(self.fake), "add_note"],
                               "katalog": str(self.cwd_cli), "aktor": "agent_0001"},
            "pasy": {"pas_kod": {"zrodlo": str(self.zrodlo), "galaz": "main",
                                 "wyklucz": ["jobs/bank/"]}},
        }
        self.cfg_plik = self.tmp / "pasy.json"
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")

    # pomocnicze
    def eksport(self, **kw):
        return eksport.eksportuj(self.cfg, "pas_kod", **kw)

    def odbior(self, *extra):
        return odbior.main(["--config", str(self.cfg_plik), *extra])

    def wynik(self, nazwa, done=None, surowy=None):
        folder = self.pas / "output" / nazwa
        folder.mkdir(parents=True)
        if surowy is not None:
            zapisz(folder / "DONE.json", surowy)
        elif done is not None:
            zapisz(folder / "DONE.json", json.dumps(done))
        return folder

    def wywolania(self):
        plik = self.fake.parent / "wywolania.jsonl"
        if not plik.exists():
            return []
        return [json.loads(l) for l in plik.read_text(encoding="utf-8").splitlines()]

    def nowe(self):
        plik = self.korzen / "_nowe.json"
        return json.loads(plik.read_text(encoding="utf-8")) if plik.exists() else []

    def stan(self):
        return json.loads((self.pas / "_stan_odbioru.json").read_text(encoding="utf-8"))


class TestEksport(BazaTestu):
    def test_pierwszy_eksport(self):
        self.assertEqual(self.eksport(), (0, "wyeksportowano"))
        repo = self.pas / "repo"
        self.assertTrue((repo / "README.md").is_file())
        self.assertTrue((repo / "src" / "pkg" / "mod.py").is_file())
        self.assertTrue((repo / "jobs" / "inne" / "y.py").is_file())
        self.assertTrue((repo / "config.example.json").is_file())
        self.assertFalse((repo / "jobs" / "bank").exists())
        self.assertEqual(git("rev-list", "--count", "HEAD", cwd=repo), "1")
        self.assertEqual(git("log", "-1", "--format=%s", cwd=repo), f"baza {self.hash1}")
        self.assertEqual(git("remote", cwd=repo), "")
        self.assertEqual(git("config", "user.name", cwd=repo), "gemini_lane")
        self.assertEqual(git("config", "core.autocrlf", cwd=repo), "false")
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")
        self.assertFalse((self.pas / "repo.nowe").exists())
        self.assertFalse((self.pas / "repo.stare").exists())
        baza = json.loads((self.pas / "BAZA.json").read_text(encoding="utf-8"))
        self.assertEqual(baza["hash"], self.hash1)
        self.assertEqual(baza["galaz"], "main")
        self.assertEqual(baza["zrodlo"], str(self.zrodlo))
        self.assertEqual(baza["wykluczone"], ["jobs/bank/"])
        self.assertEqual(baza["plikow"], 5)
        self.assertIn("data_eksportu", baza)
        log = (self.korzen / "_logi" / "eksport.log").read_text(encoding="utf-8")
        self.assertIn("wyeksportowano", log)

    def test_drugi_eksport_aktualna(self):
        self.eksport()
        baza_przed = (self.pas / "BAZA.json").read_text(encoding="utf-8")
        self.assertEqual(self.eksport(), (0, "aktualna"))
        self.assertEqual((self.pas / "BAZA.json").read_text(encoding="utf-8"), baza_przed)
        log = (self.korzen / "_logi" / "eksport.log").read_text(encoding="utf-8")
        self.assertIn("aktualna", log)

    def test_odswiezenie_po_nowym_commicie(self):
        self.eksport()
        zapisz(self.zrodlo / "src" / "nowy.py", "N = 3\n")
        (self.zrodlo / "README.md").unlink()
        hash2 = commit(self.zrodlo, "drugi")
        self.assertEqual(self.eksport(), (0, "wyeksportowano"))
        repo = self.pas / "repo"
        self.assertTrue((repo / "src" / "nowy.py").is_file())
        self.assertFalse((repo / "README.md").exists())
        self.assertEqual(git("rev-list", "--count", "HEAD", cwd=repo), "1")
        baza = json.loads((self.pas / "BAZA.json").read_text(encoding="utf-8"))
        self.assertEqual(baza["hash"], hash2)
        self.assertFalse((self.pas / "repo.stare").exists())

    def test_odmowa_paczka_w_toku(self):
        self.wynik("ZAD-1_2026-11-26")  # folder bez DONE.json
        self.assertEqual(self.eksport()[0], 3)
        self.assertFalse((self.pas / "repo").exists())

    def test_odmowa_brudne_repo(self):
        self.eksport()
        zapisz(self.pas / "repo" / "smiec.txt")
        zapisz(self.zrodlo / "nowy.txt")
        commit(self.zrodlo, "drugi")
        self.assertEqual(self.eksport()[0], 3)
        self.assertTrue((self.pas / "repo" / "smiec.txt").exists())
        self.assertFalse((self.pas / "repo" / "nowy.txt").exists())

    def test_sekret_przy_pierwszym_eksporcie(self):
        zapisz(self.zrodlo / ".env", "KLUCZ=1\n")
        commit(self.zrodlo, "env")
        self.assertEqual(self.eksport(), (4, "sekrety"))
        self.assertFalse((self.pas / "repo").exists())
        self.assertFalse((self.pas / "repo.nowe").exists())
        self.assertFalse((self.pas / "BAZA.json").exists())

    def test_sekret_nie_zmienia_istniejacego_repo(self):
        self.eksport()
        baza_przed = (self.pas / "BAZA.json").read_text(encoding="utf-8")
        zapisz(self.zrodlo / "podfolder" / "config.json", "{}\n")
        commit(self.zrodlo, "config")
        self.assertEqual(self.eksport()[0], 4)
        self.assertFalse((self.pas / "repo.nowe").exists())
        self.assertFalse((self.pas / "repo" / "podfolder").exists())
        self.assertEqual((self.pas / "BAZA.json").read_text(encoding="utf-8"), baza_przed)

    def test_wzorce_sekretow(self):
        sekrety = [".env", "a/.env.local", "k.pem", "x/y.key", "c.pfx", ".dev.vars",
                   "credentials.txt", "moj_secret_x.txt", "api-token.json",
                   "config.json", "a/b/config.json", "app.config.json"]
        for s in sekrety:
            self.assertTrue(eksport.jest_sekretem(s), s)
        ok = ["config.example.json", "app.config.example.json", "src/app.py",
              "README.md", "environment.md", "tokens.py"]
        for s in ok:
            self.assertFalse(eksport.jest_sekretem(s), s)

    def test_path_traversal_i_wykluczenia(self):
        tar_plik = self.tmp / "zly.tar"
        with tarfile.open(tar_plik, "w") as tf:
            for nazwa in ("../ucieczka.txt", "/abs.txt", "a/../../b.txt", "dobry.txt",
                          "jobs/bank/x.py"):
                dane = b"dane"
                info = tarfile.TarInfo(nazwa)
                info.size = len(dane)
                tf.addfile(info, io.BytesIO(dane))
        cel = self.tmp / "cel"
        pliki, sekrety = eksport.rozpakuj(tar_plik, cel, ["jobs/bank/"])
        self.assertEqual(pliki, ["dobry.txt"])
        self.assertEqual(sekrety, [])
        self.assertEqual(sorted(p.name for p in cel.rglob("*")), ["dobry.txt"])
        self.assertFalse((self.tmp / "ucieczka.txt").exists())

    def test_usuwanie_tylko_wewnatrz_pasa(self):
        poza = self.tmp / "poza"
        poza.mkdir()
        with self.assertRaises(ValueError):
            eksport.usun(poza, self.pas)
        with self.assertRaises(ValueError):
            eksport.usun(self.pas, self.pas)
        self.assertTrue(poza.exists())

    def test_nieudana_podmiana_kod_5(self):
        self.eksport()
        zapisz(self.zrodlo / "nowy.txt")
        commit(self.zrodlo, "drugi")
        hash_przed = json.loads((self.pas / "BAZA.json").read_text(encoding="utf-8"))["hash"]
        with mock.patch("eksport.os.rename", side_effect=PermissionError("zablokowany")):
            self.assertEqual(self.eksport(), (5, "blokada"))
        self.assertTrue((self.pas / "repo" / "README.md").exists())
        self.assertFalse((self.pas / "repo" / "nowy.txt").exists())
        self.assertFalse((self.pas / "repo.nowe").exists())
        baza = json.loads((self.pas / "BAZA.json").read_text(encoding="utf-8"))
        self.assertEqual(baza["hash"], hash_przed)
        # kolejna proba po odblokowaniu dziala
        self.assertEqual(self.eksport(), (0, "wyeksportowano"))

    def test_dry_run_niczego_nie_zapisuje(self):
        przed = migawka(self.korzen)
        self.assertEqual(self.eksport(dry_run=True), (0, "dry-run"))
        self.assertEqual(migawka(self.korzen), przed)
        self.assertFalse((self.korzen / "_logi").exists())

    def test_dry_run_przez_main(self):
        przed = migawka(self.korzen)
        kod = eksport.main(["--config", str(self.cfg_plik), "--pas", "pas_kod", "--dry-run"])
        self.assertEqual(kod, 0)
        self.assertEqual(migawka(self.korzen), przed)

    def test_uruchomienie_jako_skrypt_izolowane(self):
        wynik = subprocess.run(
            [sys.executable, "-I", str(KOD / "eksport.py"), "--config", str(self.cfg_plik),
             "--pas", "pas_kod"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(wynik.returncode, 0, wynik.stdout + wynik.stderr)
        self.assertTrue((self.pas / "repo" / "README.md").exists())

    def test_zly_pas_w_konfiguracji(self):
        self.assertEqual(eksport.eksportuj(self.cfg, "nie_ma")[0], 2)


class TestOdbior(BazaTestu):
    NAZWA = "ZAD-123_2026-11-26"

    def test_odbior_z_numerem_zadania(self):
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "Zrobione"})
        self.assertEqual(self.odbior(), 0)
        wywolania = self.wywolania()
        self.assertEqual(len(wywolania), 1)
        w = wywolania[0]
        self.assertEqual(w["argv"][0], "add_note")
        self.assertEqual(w["argv"][1], "--json-file")
        self.assertEqual(w["argv"][3:], ["--actor", "agent_0001", "--reason", "gemini_lane odbior"])
        self.assertTrue(os.path.samefile(w["cwd"], self.cwd_cli))
        self.assertEqual(w["json"], {
            "id": "ZAD-123",
            "text": "[gemini_lane] Paczka ZAD-123 gotowa (ok): Zrobione. "
                    f"Wynik: _gemini_lane/pas_kod/output/{self.NAZWA}/ (RAPORT.md, zmiany.patch). "
                    "Do przegladu przez agenta pasma."})
        self.assertFalse(os.path.exists(w["argv"][2]))  # plik tymczasowy usuniety
        self.assertEqual(self.stan()["odebrane"], [self.NAZWA])
        nowe = self.nowe()
        self.assertEqual(len(nowe), 1)
        self.assertEqual({k: nowe[0][k] for k in ("pas", "folder", "task", "status")},
                         {"pas": "pas_kod", "folder": self.NAZWA, "task": "ZAD-123",
                          "status": "ok"})
        self.assertIn("czas", nowe[0])
        # drugi przebieg nie wola CLI ponownie
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(len(self.wywolania()), 1)
        self.assertEqual(len(self.nowe()), 1)
        self.assertTrue((self.korzen / "_logi" / "odbior.log").exists())
        self.assertFalse((self.korzen / "_logi" / "odbior.lock").exists())

    def test_nowe_json_dopisuje_do_aktualnej_zawartosci(self):
        zapisz(self.korzen / "_nowe.json", json.dumps([{"pas": "inny", "folder": "f"}]))
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.odbior()
        self.assertEqual([w["pas"] for w in self.nowe()], ["inny", "pas_kod"])

    def test_skracanie_podsumowania(self):
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "czesciowo",
                                "podsumowanie": "a" * 500})
        self.odbior()
        tekst = self.wywolania()[0]["json"]["text"]
        self.assertIn("a" * 297 + "...", tekst)
        self.assertNotIn("a" * 298, tekst)
        self.assertIn("(czesciowo)", tekst)

    def test_blad_cli_ponawia_w_kolejnym_przebiegu(self):
        zapisz(self.fake.parent / "blad.flag", "")
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.odbior()
        self.assertEqual(len(self.wywolania()), 1)
        self.assertFalse((self.pas / "_stan_odbioru.json").exists())
        self.assertEqual(self.nowe(), [])
        (self.fake.parent / "blad.flag").unlink()
        self.odbior()
        self.assertEqual(len(self.wywolania()), 2)
        self.assertEqual(self.stan()["odebrane"], [self.NAZWA])
        self.assertEqual(len(self.nowe()), 1)

    def test_brak_cli_nie_przerywa(self):
        self.cfg["zaczep_notatek"]["polecenie"] = [str(self.tmp / "nie_ma_takiego.exe"), "add_note"]
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior(), 0)
        self.assertFalse((self.pas / "_stan_odbioru.json").exists())

    def test_zly_json_done(self):
        self.wynik("ZAD-77_2026-11-26", surowy="{to nie jest json")
        self.odbior()
        wywolania = self.wywolania()
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(wywolania[0]["json"]["id"], "ZAD-77")
        self.assertIn("(blad-done)", wywolania[0]["json"]["text"])
        self.assertEqual(self.nowe()[0]["status"], "blad-done")
        self.assertEqual(self.nowe()[0]["task"], "ZAD-77")

    def test_bez_zaczepu_notatek_tylko_nowe_json(self):
        del self.cfg["zaczep_notatek"]          # domyslnie zaczep notatek jest wylaczony
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(self.wywolania(), [])
        self.assertEqual(self.stan()["odebrane"], [self.NAZWA])
        self.assertEqual([w["task"] for w in self.nowe()], ["ZAD-123"])

    def test_folder_bez_numeru_zadania(self):
        self.wynik("bez_numeru_2026-11-26", {"id": "x", "status": "ok", "podsumowanie": "p"})
        self.odbior()
        self.assertEqual(self.wywolania(), [])
        nowe = self.nowe()
        self.assertEqual(len(nowe), 1)
        self.assertIsNone(nowe[0]["task"])
        self.assertEqual(self.stan()["odebrane"], ["bez_numeru_2026-11-26"])
        self.odbior()
        self.assertEqual(len(self.nowe()), 1)

    def test_numer_z_id_ma_pierwszenstwo_przed_nazwa(self):
        self.wynik("ZAD-1_2026-11-26", {"id": "ZAD-2", "status": "ok", "podsumowanie": "p"})
        self.odbior()
        self.assertEqual(self.wywolania()[0]["json"]["id"], "ZAD-2")

    def test_zawieszona_paczka_jednorazowo(self):
        folder = self.wynik("ZAD-5_2026-11-26")
        stare = time.time() - 7 * 3600
        os.utime(folder, (stare, stare))
        self.wynik("ZAD-6_2026-11-26")  # swieza paczka w toku, bez wpisu
        self.odbior()
        self.odbior()
        nowe = self.nowe()
        self.assertEqual(len(nowe), 1)
        self.assertEqual(nowe[0]["status"], "zawieszona")
        self.assertEqual(nowe[0]["folder"], "ZAD-5_2026-11-26")
        self.assertEqual(nowe[0]["task"], "ZAD-5")
        self.assertEqual(self.wywolania(), [])
        self.assertEqual(self.stan()["zawieszone"], ["ZAD-5_2026-11-26"])
        # paczka w toku blokuje odswiezanie kopii
        self.assertFalse((self.pas / "repo").exists())

    def test_odswiezenie_kopii_gdy_brak_paczki_w_toku(self):
        self.assertEqual(self.odbior(), 0)
        self.assertTrue((self.pas / "repo" / "README.md").exists())
        zapisz(self.zrodlo / "nowy.txt")
        commit(self.zrodlo, "drugi")
        self.odbior()
        self.assertTrue((self.pas / "repo" / "nowy.txt").exists())

    def test_brudne_repo_to_nie_blad(self):
        self.odbior()
        zapisz(self.pas / "repo" / "smiec.txt")
        zapisz(self.zrodlo / "nowy.txt")
        commit(self.zrodlo, "drugi")
        self.assertEqual(self.odbior(), 0)
        self.assertFalse((self.pas / "repo" / "nowy.txt").exists())

    def test_blad_jednego_pasa_nie_przerywa_pozostalych(self):
        self.cfg["pasy"] = {"zepsuty": {"zrodlo": "x", "galaz": "main"},
                            "pas_kod": self.cfg["pasy"]["pas_kod"]}
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior(), 1)
        self.assertEqual(len(self.wywolania()), 1)
        log = (self.korzen / "_logi" / "odbior.log").read_text(encoding="utf-8")
        self.assertIn("[zepsuty]", log)

    def test_swieza_blokada_pomija_przebieg(self):
        zapisz(self.korzen / "_logi" / "odbior.lock", "99999")
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(self.wywolania(), [])
        self.assertTrue((self.korzen / "_logi" / "odbior.lock").exists())

    def test_martwa_blokada_jest_przejmowana(self):
        lock = self.korzen / "_logi" / "odbior.lock"
        zapisz(lock, "99999")
        stare = time.time() - 31 * 60
        os.utime(lock, (stare, stare))
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(len(self.wywolania()), 1)
        self.assertFalse(lock.exists())

    def test_dry_run_niczego_nie_zapisuje(self):
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        stare = self.wynik("ZAD-9_2026-11-26")
        t = time.time() - 8 * 3600
        os.utime(stare, (t, t))
        przed = migawka(self.korzen)
        self.assertEqual(self.odbior("--dry-run"), 0)
        self.assertEqual(migawka(self.korzen), przed)
        self.assertEqual(self.wywolania(), [])

    def test_dry_run_bez_paczek_nie_tworzy_repo(self):
        przed = migawka(self.korzen)
        self.assertEqual(self.odbior("--dry-run"), 0)
        self.assertEqual(migawka(self.korzen), przed)

    def test_uruchomienie_jako_skrypt_izolowane(self):
        self.wynik(self.NAZWA, {"id": "ZAD-123", "status": "ok", "podsumowanie": "p"})
        wynik = subprocess.run(
            [sys.executable, "-I", str(KOD / "odbior.py"), "--config", str(self.cfg_plik)],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(wynik.returncode, 0, wynik.stdout + wynik.stderr)
        self.assertEqual(len(self.wywolania()), 1)

    def test_sprzatanie_kopii_roboczych(self):
        prace = self.pas / "prace"
        for i in range(1, 6):
            zapisz(prace / f"ZAD-{i}" / "repo" / "a.txt")
        os.chmod(prace / "ZAD-1" / "repo" / "a.txt", stat.S_IREAD)     # jak obiekty w .git
        f1 = self.wynik("ZAD-1_2026-11-26", {"id": "ZAD-1", "status": "ok", "podsumowanie": "p"})
        zapisz(f1 / "ODBIOR.md", "przyjeta: tak\n")
        self.wynik("ZAD-2_2026-11-26", {"id": "ZAD-2", "status": "ok", "podsumowanie": "p"})  # swiezy
        f3 = self.wynik("ZAD-3_2026-11-22", {"id": "ZAD-3", "status": "ok", "podsumowanie": "p"})
        stare = time.time() - 4 * 24 * 3600
        os.utime(f3 / "DONE.json", (stare, stare))
        f4 = self.wynik("ZAD-4_2026-11-20")                     # bez DONE.json, stary
        os.utime(f4, (stare, stare))
        # ZAD-5: bez folderu wyniku
        self.assertEqual(self.odbior("--dry-run"), 0)
        self.assertEqual(sorted(p.name for p in prace.iterdir()), [f"ZAD-{i}" for i in range(1, 6)])
        self.assertEqual(self.odbior(), 0)
        self.assertEqual(sorted(p.name for p in prace.iterdir()), ["ZAD-2", "ZAD-4", "ZAD-5"])
        log = (self.korzen / "_logi" / "odbior.log").read_text(encoding="utf-8")
        self.assertIn("usunieto kopie robocza prace/ZAD-1", log)
        # ODBIOR.md dla ZAD-2 -> kolejny przebieg usuwa
        zapisz(self.pas / "output" / "ZAD-2_2026-11-26" / "ODBIOR.md", "przyjeta: nie\n")
        self.odbior()
        self.assertEqual(sorted(p.name for p in prace.iterdir()), ["ZAD-4", "ZAD-5"])

    def test_sprzatanie_tylko_gdy_kazdy_wynik_ma_done(self):
        zapisz(self.pas / "prace" / "ZAD-1" / "repo" / "a.txt")
        f = self.wynik("ZAD-1_2026-11-25", {"id": "ZAD-1", "status": "ok", "podsumowanie": "p"})
        zapisz(f / "ODBIOR.md", "x\n")
        self.wynik("ZAD-1_2026-11-26")                          # druga proba w toku
        self.odbior()
        self.assertTrue((self.pas / "prace" / "ZAD-1" / "repo" / "a.txt").is_file())


class TestModulyITesty(BazaTestu):
    """node_modules w kopii repo i wzorzec bledow testow."""

    def setUp(self):
        super().setUp()
        zapisz(self.zrodlo / ".gitignore", "node_modules/\n")
        zapisz(self.zrodlo / "web" / "package-lock.json", '{"v": 1}\n')
        zapisz(self.zrodlo / "web" / "a.ts", "export const a = 1\n")
        self.hash1 = commit(self.zrodlo, "web")
        zapisz(self.zrodlo / "web" / "node_modules" / "pkg" / "index.js", "module.exports = 1\n")
        self.pas_cfg = self.cfg["pasy"]["pas_kod"]
        self.pas_cfg["moduly"] = ["web/node_modules"]
        self.popen = mock.patch.object(eksport, "uruchom_w_tle").start()
        self.addCleanup(mock.patch.stopall)

    def nm(self):
        return self.pas / "repo" / "web" / "node_modules"

    def test_kopia_zgodna_z_lockiem(self):
        self.assertEqual(self.eksport(), (0, "wyeksportowano"))
        self.assertTrue((self.nm() / "pkg" / "index.js").is_file())
        znak = json.loads((self.nm() / eksport.ZNACZNIK_MODULOW).read_text(encoding="utf-8"))
        self.assertEqual(znak["lock_sha"], eksport.sha_pliku(self.zrodlo / "web" / "package-lock.json"))
        self.assertEqual(git("status", "--porcelain", cwd=self.pas / "repo"), "")
        self.popen.assert_not_called()          # bez "testy" w konfiguracji nie liczymy wzorca

    def test_odswiezenie_przenosi_moduly(self):
        self.eksport()
        zapisz(self.nm() / "slad.txt", "ten sam folder\n")
        zapisz(self.zrodlo / "web" / "b.ts", "export const b = 2\n")
        commit(self.zrodlo, "drugi")
        self.assertEqual(self.eksport(), (0, "wyeksportowano"))
        self.assertTrue((self.nm() / "slad.txt").is_file())     # przeniesione, nie kopiowane od nowa
        self.assertTrue((self.pas / "repo" / "web" / "b.ts").is_file())

    def test_inny_lock_w_zrodle(self):
        zapisz(self.zrodlo / "web" / "package-lock.json", '{"v": 2}\n')   # zmiana nie w commicie
        self.eksport()
        self.assertFalse(self.nm().exists())
        self.assertIn("brak kopii zgodnej", (self.korzen / "_logi" / "eksport.log").read_text(encoding="utf-8"))

    def test_moduly_z_worktree_galezi(self):
        """Lock z commitu galezi (inny niz w kopii roboczej zrodla) -> node_modules z worktree tej galezi."""
        git("checkout", "-q", "-b", "nowa", cwd=self.zrodlo)
        zapisz(self.zrodlo / "web" / "package-lock.json", '{"v": 2}\n')
        commit(self.zrodlo, "nowy lock")
        git("checkout", "-q", "main", cwd=self.zrodlo)
        wt = self.tmp / "wt_nowa"
        git("worktree", "add", "-q", str(wt), "nowa", cwd=self.zrodlo)
        zapisz(wt / "web" / "node_modules" / "pkg" / "index.js", "module.exports = 2\n")
        # migawka main ma lock v1 -> kopia ze zrodla; zmiana galezi pasa na "nowa" -> lock v2 -> z worktree
        self.pas_cfg["galaz"] = "nowa"
        self.eksport()
        self.assertEqual((self.nm() / "pkg" / "index.js").read_text(encoding="utf-8"), "module.exports = 2\n")
        znak = json.loads((self.nm() / eksport.ZNACZNIK_MODULOW).read_text(encoding="utf-8"))
        self.assertEqual(Path(znak["z"]).resolve(), (wt / "web" / "node_modules").resolve())

    def test_moduly_niezgodne_z_lockiem_odrzucone(self):
        lock = {"packages": {"": {"devDependencies": {"pkg": "^1.0.0"}},
                             "node_modules/pkg": {"version": "1.2.3"}}}
        zapisz(self.zrodlo / "web" / "package-lock.json", json.dumps(lock))
        commit(self.zrodlo, "lock z wersja")
        zapisz(self.zrodlo / "web" / "node_modules" / "pkg" / "package.json", '{"version": "1.0.0"}')
        self.eksport()
        self.assertFalse(self.nm().exists())                     # zainstalowane 1.0.0, lock chce 1.2.3
        zapisz(self.zrodlo / "web" / "node_modules" / "pkg" / "package.json", '{"version": "1.2.3"}')
        self.eksport()
        self.assertTrue((self.nm() / "pkg" / "package.json").is_file())

    def test_lock_zmieniony_w_commicie_kopiuje_od_nowa(self):
        self.eksport()
        zapisz(self.nm() / "slad.txt", "stary\n")
        zapisz(self.zrodlo / "web" / "package-lock.json", '{"v": 2}\n')
        commit(self.zrodlo, "nowy lock")
        self.eksport()
        self.assertFalse((self.nm() / "slad.txt").exists())
        self.assertTrue((self.nm() / "pkg" / "index.js").is_file())

    def test_bez_gitignore_nie_kopiuje(self):
        (self.zrodlo / ".gitignore").unlink()
        shutil.rmtree(self.zrodlo / "web" / "node_modules")      # inaczej commit by je wciagnal
        commit(self.zrodlo, "bez ignore")
        zapisz(self.zrodlo / "web" / "node_modules" / "pkg" / "index.js", "module.exports = 1\n")
        self.eksport()
        self.assertFalse(self.nm().exists())
        self.assertIn("nie jest w .gitignore", (self.korzen / "_logi" / "eksport.log").read_text(encoding="utf-8"))

    def test_wzorzec_w_tle_raz_na_hash(self):
        self.pas_cfg["testy"] = {"katalog": "web"}
        self.eksport()
        self.assertEqual(self.popen.call_count, 1)
        cmd = self.popen.call_args[0][0]
        self.assertIn("testy_baza.py", cmd[2])
        self.assertEqual(cmd[-2:], ["--hash", self.hash1])
        folder = self.pas / "TESTY_BAZA" / self.hash1
        self.assertEqual(cmd[cmd.index("--repo") + 1], str(self.pas / "repo"))
        self.assertEqual(cmd[cmd.index("--wynik") + 1], str(folder))
        self.assertTrue(eksport.trwa_wzorzec(self.pas, self.hash1))
        self.eksport()                                       # trwa -> bez drugiego startu
        self.assertEqual(self.popen.call_count, 1)
        (folder / "_trwa").unlink()
        zapisz(folder / "stan.json", json.dumps({"hash": self.hash1, "ok": True}))
        self.eksport()                                       # gotowy wzorzec dla tego hasha
        self.assertEqual(self.popen.call_count, 1)
        self.assertFalse(eksport.trwa_wzorzec(self.pas, self.hash1))
        # nowy commit -> osobny folder wzorca, stary zostaje dla paczek z ta baza
        zapisz(self.zrodlo / "web" / "b.ts", "export const b = 2\n")
        hash2 = commit(self.zrodlo, "drugi")
        self.eksport()
        self.assertEqual(self.popen.call_count, 2)
        self.assertTrue(eksport.trwa_wzorzec(self.pas, hash2))
        self.assertTrue((folder / "stan.json").is_file())

    def test_nieudany_wzorzec(self):
        self.pas_cfg["testy"] = {"katalog": "web"}
        folder = self.pas / "TESTY_BAZA" / self.hash1
        zapisz(folder / "stan.json", json.dumps({"hash": self.hash1, "ok": False}))
        repo = self.pas / "repo"
        # relay: nieudany wzorzec nie blokuje i nie jest ponawiany
        self.assertEqual(eksport.wzorzec_testow(self.pas_cfg, self.pas, repo, self.hash1, print, "x",
                                                ponow_nieudany=False), "nieudany")
        # eksport: ponawia najwyzej co 6 h
        self.assertEqual(eksport.wzorzec_testow(self.pas_cfg, self.pas, repo, self.hash1, print, "x"), "nieudany")
        stare = time.time() - 7 * 3600
        os.utime(folder / "stan.json", (stare, stare))
        self.assertEqual(eksport.wzorzec_testow(self.pas_cfg, self.pas, repo, self.hash1, print, "x"),
                         "uruchomiony")
        self.assertEqual(self.popen.call_count, 1)

    def test_usun_junction_zostawia_cel(self):
        if os.name != "nt":
            self.skipTest("junction tylko Windows")
        cel = self.tmp / "cel_poza_pasem"
        zapisz(cel / "wazne.txt", "nie kasowac\n")
        link = self.pas / "link"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(cel)], check=True, capture_output=True)
        eksport.usun(link, self.pas)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue((cel / "wazne.txt").is_file())


class RelayTestu(BazaTestu):
    """Relay z atrapa agentapi (uruchom_rozmowe podmieniona): kopie robocze, odmowy, rownoleglosc."""
    AGENT = "agent_0099"

    def setUp(self):
        super().setUp()
        # relay po kazdym biegu startuje w tle automat i odbior; w testach bez prawdziwych procesow
        p_po = mock.patch.object(relay, "po_biegu", lambda *a, **k: None)
        p_po.start()
        self.addCleanup(p_po.stop)
        # odstep miedzy startami rozmow wylaczony: te testy startuja wiele rozmow w jednym biegu
        # (odstep sprawdza test_odstep_startow.py)
        p_odstep = mock.patch.object(okna_pul, "ODSTEP_STARTOW_S", 0)
        p_odstep.start()
        self.addCleanup(p_odstep.stop)

    def ustaw(self, **pola):
        self.lane = self.korzen / self.AGENT
        (self.lane / "input").mkdir(parents=True, exist_ok=True)
        (self.lane / "output").mkdir(exist_ok=True)
        self.pas_relay = {"zrodlo": str(self.zrodlo), "galaz": "main", "wyklucz": ["jobs/bank/"], **pola}
        self.cfg["pasy"][self.AGENT] = self.pas_relay
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))
        self.rozmowy = []

        def rozmowa(exe, model, tytul, tekst):
            self.rozmowy.append({"model": model, "tytul": tytul, "tekst": tekst})
            return 0, json.dumps({"conversationId": f"11111111-2222-3333-4444-{len(self.rozmowy):012d}"}), ""

        for nazwa, wartosc in (("KORZEN", self.korzen), ("PROMPT", KOD / "prompt_antigravity.md"),
                               ("PASY", None), ("ROZMOWY_DB", self.tmp / "conv"),
                               ("znajdz_agentapi", lambda: "agentapi"), ("uruchom_rozmowe", rozmowa)):
            p = mock.patch.object(relay, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ANTIGRAVITY_EXECUTABLE_DATA_DIR", None)
        self.nr = 0

    def paczka(self, id_, **pola):
        p = self.lane / "input" / id_
        zapisz(p / "PACZKA.md", "# P\n" + "".join(f"- **{k}:** {v}\n" for k, v in pola.items()))
        zapisz(p / "GOTOWA", "")
        self.nr += 1
        t = time.time() - 1000 + self.nr                       # kolejnosc GOTOWA = kolejnosc wywolan
        os.utime(p / "GOTOWA", (t, t))

    def relay(self):
        return relay.main(["--agent", self.AGENT])

    def paczki_rozmow(self):
        return [re.findall(r"(\S+) \(work in prace", r["tekst"]) for r in self.rozmowy]

    def zakoncz(self, id_):
        zapisz(self.lane / "output" / f"{id_}_2026-11-26" / "DONE.json", "{}")

    def baza(self, id_):
        return json.loads((self.lane / "prace" / id_ / "BAZA.json").read_text(encoding="utf-8"))

    def done(self, id_):
        return json.loads(next((self.lane / "output").glob(id_ + "_*")).joinpath("DONE.json")
                          .read_text(encoding="utf-8"))

    def raport(self, id_):
        return next((self.lane / "output").glob(id_ + "_*")).joinpath("RAPORT.md").read_text(encoding="utf-8")

    def po_limicie_czekania_na_moduly(self, *ids):
        """Stan relaya jak po 30 min czekania na moduly: paczki startuja mimo braku testow."""
        stan = {"_czeka_moduly": {i: time.time() - relay.CZEKAJ_NA_MODULY_S - 60 for i in ids}}
        zapisz(self.lane / f"relay_stan_{self.AGENT}.json", json.dumps(stan))


class TestRelay(RelayTestu):
    def test_baza_z_hasha_i_tagu(self):
        git("tag", "-a", "v1", "-m", "wydanie", self.hash1, cwd=self.zrodlo)
        zapisz(self.zrodlo / "src" / "nowy.py", "N = 3\n")
        hash2 = commit(self.zrodlo, "drugi")
        self.ustaw(rownolegle=3)
        self.paczka("ZAD-1", Baza=self.hash1[:8])
        self.paczka("ZAD-2", Baza="v1")
        self.paczka("ZAD-3", Baza=f"`{self.hash1}`")
        self.paczka("ZAD-4")                                     # bez pola: czubek main
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1", "ZAD-2"], ["ZAD-3"], ["ZAD-4"]])
        for i in ("ZAD-1", "ZAD-2", "ZAD-3"):
            repo = self.lane / "prace" / i / "repo"
            self.assertEqual(self.baza(i)["hash"], self.hash1)
            self.assertFalse((repo / "src" / "nowy.py").exists())
            self.assertEqual(git("log", "-1", "--format=%s", cwd=repo), f"baza {self.hash1}")
            self.assertEqual(git("status", "--porcelain", cwd=repo), "")
        self.assertEqual(self.baza("ZAD-4")["hash"], hash2)
        self.assertEqual(self.baza("ZAD-4")["baza_z"], "czubek main")
        self.assertTrue((self.lane / "prace" / "ZAD-4" / "repo" / "src" / "nowy.py").is_file())
        self.assertFalse((self.lane / "repo").exists())           # migawka main pasa nietknieta

    def test_galaz_i_nieistniejacy_commit_blokada(self):
        git("branch", "feature", cwd=self.zrodlo)
        self.ustaw()
        self.paczka("ZAD-1", Baza="feature")
        self.paczka("ZAD-2", Baza="deadbeef")
        self.paczka("ZAD-3", Baza="main")
        self.paczka("ZAD-4", Porownaj="feature")
        self.paczka("ZAD-5", Typ="poprawka")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.rozmowy, [])
        for i in range(1, 6):
            d = self.done(f"ZAD-{i}")
            self.assertEqual((d["id"], d["status"], d["model"], d["baza"]), (f"ZAD-{i}", "blokada", "relay", None))
            self.assertIn("koniec", d)
        self.assertIn("nazwa galezi", self.raport("ZAD-1"))
        self.assertIn("nie jest commitem", self.raport("ZAD-2"))
        self.assertIn("Porownaj", self.raport("ZAD-4"))
        self.assertFalse((self.lane / "prace").exists())
        self.assertEqual(self.relay(), 0)                         # wynik jest, wiec paczek juz nie bierze
        self.assertEqual(self.rozmowy, [])

    def test_porownaj_dwa_commity(self):
        zapisz(self.zrodlo / "src" / "app.py", "print('app 2')\n")
        zapisz(self.zrodlo / "src" / "nowy.py", "N = 3\n")
        zapisz(self.zrodlo / "jobs" / "bank" / "z.py", "tajne 2\n")
        (self.zrodlo / "README.md").unlink()
        hash2 = commit(self.zrodlo, "drugi")
        self.ustaw()
        self.paczka("ZAD-1", Baza=hash2, Porownaj=self.hash1[:7], Typ="recenzja")
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        repo = self.lane / "prace" / "ZAD-1" / "repo"
        self.assertEqual(git("rev-list", "--count", "HEAD", cwd=repo), "2")
        self.assertEqual(git("log", "-1", "--format=%s", "HEAD~1", cwd=repo), f"porownaj {self.hash1}")
        self.assertEqual(git("log", "-1", "--format=%s", cwd=repo), f"baza {hash2}")
        zmiany = set(git("diff", "--name-status", "HEAD~1", "HEAD", cwd=repo).splitlines())
        self.assertEqual(zmiany, {"D\tREADME.md", "M\tsrc/app.py", "A\tsrc/nowy.py"})
        self.assertFalse((repo / "jobs" / "bank").exists())
        self.assertEqual(git("status", "--porcelain", cwd=repo), "")
        b = self.baza("ZAD-1")
        self.assertEqual((b["hash"], b["porownaj"], b["typ"]), (hash2, self.hash1, "recenzja"))

    def test_wykluczenia_i_sekrety_w_kopii(self):
        zapisz(self.zrodlo / "web" / ".env", "KLUCZ=1\n")
        czubek = commit(self.zrodlo, "env")
        self.ustaw(rownolegle=2)
        self.paczka("ZAD-1")                                     # czubek z .env
        self.paczka("ZAD-2", Baza=self.hash1)
        self.paczka("ZAD-3", Baza=self.hash1, Porownaj=czubek)  # sekret w commicie Porownaj
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-2"]])
        for i in ("ZAD-1", "ZAD-3"):
            self.assertEqual(self.done(i)["status"], "blokada")
            self.assertIn("sekretow", self.raport(i))
            self.assertFalse((self.lane / "prace" / i).exists())
        repo = self.lane / "prace" / "ZAD-2" / "repo"
        self.assertFalse((repo / "jobs" / "bank").exists())
        self.assertTrue((repo / "jobs" / "inne" / "y.py").is_file())
        self.assertTrue((repo / "config.example.json").is_file())
        self.assertEqual(self.baza("ZAD-2")["wykluczone"], ["jobs/bank/"])

    def test_rownolegle_2_trzecia_czeka(self):
        self.ustaw(rownolegle=2)
        self.paczka("ZAD-1", Model="neon-high")
        self.paczka("ZAD-2", Model="neon-xhigh")
        self.paczka("ZAD-3", Model="neon-medium")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"], ["ZAD-2"]])
        self.assertEqual([r["model"] for r in self.rozmowy], ["gemini-4-neon-high", "gemini-4-neon-xhigh"])
        self.relay()                                              # swieze rozmowy bez folderu zajmuja miejsca
        (self.lane / "output" / "ZAD-1_2026-11-26").mkdir()      # model zaczal ZAD-1
        self.relay()
        self.assertEqual(len(self.rozmowy), 2)
        self.zakoncz("ZAD-1")
        self.relay()
        self.assertEqual(self.paczki_rozmow()[2:], [["ZAD-3"]])
        stan = json.loads((self.lane / f"relay_stan_{self.AGENT}.json").read_text(encoding="utf-8"))
        self.assertEqual(len(stan["_rozmowy"]), 3)
        self.assertEqual({k for k in stan if not k.startswith("_")}, {"ZAD-1", "ZAD-2", "ZAD-3"})

    def test_rownolegle_1_jak_dzis(self):
        self.ustaw()
        obcy = self.lane / "output" / "ZAD-9_2026-11-26"
        obcy.mkdir()                                              # np. bieg reczny, bez DONE.json
        self.paczka("ZAD-1", Model="neon-medium")
        self.paczka("ZAD-2", Model="neon-medium")
        self.paczka("ZAD-3", Model="neon-medium")
        self.relay()
        self.assertEqual(self.rozmowy, [])
        zapisz(obcy / "DONE.json", "{}")
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1", "ZAD-2"]])
        self.relay()                                              # rozmowa w toku -> nic nowego
        self.assertEqual(len(self.rozmowy), 1)
        self.zakoncz("ZAD-1")
        (self.lane / "output" / "ZAD-2_2026-11-26").mkdir()      # druga paczka tej rozmowy w toku
        self.relay()
        self.assertEqual(len(self.rozmowy), 1)
        self.zakoncz("ZAD-2")
        self.relay()
        self.assertEqual(self.paczki_rozmow()[1], ["ZAD-3"])

    def test_grupowanie_po_modelu_bazie_i_typie(self):
        zapisz(self.zrodlo / "src" / "nowy.py", "N = 3\n")
        commit(self.zrodlo, "drugi")
        self.ustaw()
        self.paczka("ZAD-1", Model="neon-high")
        self.paczka("ZAD-2", Model="neon-high", Baza=self.hash1)
        self.paczka("ZAD-3", Model="neon-high", Typ="recenzja")
        self.paczka("ZAD-4", Model="neon-high")
        self.paczka("ZAD-5", Model="neon-high", Typ="recenzja")
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1", "ZAD-4"]])
        self.zakoncz("ZAD-1")
        self.zakoncz("ZAD-4")
        self.relay()
        self.assertEqual(self.paczki_rozmow()[1], ["ZAD-2"])
        self.zakoncz("ZAD-2")
        self.relay()
        self.assertEqual(self.paczki_rozmow()[2], ["ZAD-3", "ZAD-5"])

    def test_polecenie_startowe_ascii(self):
        self.ustaw()
        t = relay.tekst_promptu(self.AGENT, ["ZAD-1", "ZAD-1-b"], "gemini-4-neon-high")
        self.assertTrue(t.isascii())
        self.assertNotIn("\n", t)
        self.assertIn("ONLY these packages: ZAD-1 (work in prace\\ZAD-1\\repo), "
                      "ZAD-1-b (work in prace\\ZAD-1-b\\repo).", t)
        self.assertTrue(t.endswith("In DONE.json set the field model to: gemini-4-neon-high"))
        instr = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        self.assertIn(self.AGENT, instr)
        self.assertIn("prace", instr)
        self.paczka("ZAD-ż")                                  # ID spoza ASCII: odmowa
        self.paczka("ZAD-1")
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.assertEqual(self.done("ZAD-ż")["status"], "blokada")
        self.assertTrue(all(r["tekst"].isascii() and "\n" not in r["tekst"] for r in self.rozmowy))

    def test_pola_paczki(self):
        self.assertIsNone(relay.pole("- **Baza:** — (opcjonalnie)\n", "Baza"))
        self.assertIsNone(relay.pole("- **Baza:**\n- **Typ:** kod\n", "Baza"))
        self.assertEqual(relay.pole("- **Baza:** `abc1234`\n", "Baza"), "abc1234")
        self.assertEqual(relay.pole("* **Baza**: v1.2.\n", "Baza"), "v1.2")
        self.assertEqual(relay.pole("- **Porównaj:** abcd123\n", "Por[oó]wnaj"), "abcd123")
        szablon = szablon_paczki()
        self.assertIsNone(relay.pole(szablon, "Baza"))
        self.assertIsNone(relay.pole(szablon, "Por[oó]wnaj"))
        self.assertEqual(relay.pole(szablon, "Typ"), "kod")

    def test_brak_wpisu_pasa(self):
        self.ustaw()
        del self.cfg["pasy"][self.AGENT]
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))
        self.paczka("ZAD-1")
        self.assertEqual(self.relay(), 2)
        self.assertEqual(self.relay(), 2)
        self.assertEqual(self.rozmowy, [])
        self.assertFalse((self.lane / "prace").exists())
        log = (self.korzen / "_logi" / f"relay_{self.AGENT}.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("blad konfiguracji"), 1)


class TestRelayTesty(RelayTestu):
    """Wzorzec bledow testow per hash bazy, liczony przez relay na kopii roboczej."""

    def setUp(self):
        super().setUp()
        self.hash0 = self.hash1
        zapisz(self.zrodlo / ".gitignore", "node_modules/\n")
        zapisz(self.zrodlo / "web" / "package-lock.json", '{"v": 1}\n')
        zapisz(self.zrodlo / "web" / "a.ts", "export const a = 1\n")
        self.hash1 = commit(self.zrodlo, "web")
        zapisz(self.zrodlo / "web" / "node_modules" / "pkg" / "index.js", "module.exports = 1\n")
        p = mock.patch.object(eksport, "uruchom_w_tle")
        self.popen = p.start()
        self.addCleanup(p.stop)
        self.ustaw(rownolegle=2, moduly=["web/node_modules"], testy={"katalog": "web"})

    def test_wzorzec_raz_na_hash_i_czekanie(self):
        self.paczka("ZAD-1")
        self.paczka("ZAD-2")
        self.paczka("ZAD-3", Baza=self.hash0)                    # inna baza (bez modulow): po limicie czekania rusza
        self.po_limicie_czekania_na_moduly("ZAD-3")
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-3"]])
        self.assertEqual(self.popen.call_count, 1)
        cmd = self.popen.call_args[0][0]
        folder = self.lane / "TESTY_BAZA" / self.hash1
        self.assertEqual(cmd[cmd.index("--repo") + 1], str(self.lane / "prace" / "ZAD-1" / "repo"))
        self.assertEqual(cmd[cmd.index("--wynik") + 1], str(folder))
        self.assertTrue((folder / "_trwa").is_file())
        self.assertTrue((self.lane / "prace" / "ZAD-1" / "repo" / "web" / "node_modules" / "pkg" / "index.js")
                        .is_file())
        self.assertTrue(self.baza("ZAD-1")["testy_dostepne"])
        self.assertFalse(self.baza("ZAD-3")["testy_dostepne"])
        self.assertEqual(self.baza("ZAD-1")["testy_baza"], f"TESTY_BAZA/{self.hash1}")
        self.relay()                                              # _trwa: czeka, wzorzec nie startuje drugi raz
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self.popen.call_count, 1)
        (folder / "_trwa").unlink()
        zapisz(folder / "stan.json", json.dumps({"hash": self.hash1, "ok": False}))   # nieudany nie blokuje
        self.relay()
        self.assertEqual(self.paczki_rozmow()[1], ["ZAD-1", "ZAD-2"])
        self.assertEqual(self.popen.call_count, 1)
        self.assertEqual(git("status", "--porcelain", cwd=self.lane / "prace" / "ZAD-2" / "repo"), "")

    def test_gotowy_wzorzec_bez_ponownego_liczenia(self):
        zapisz(self.lane / "TESTY_BAZA" / self.hash1 / "stan.json", json.dumps({"hash": self.hash1, "ok": True}))
        self.paczka("ZAD-1")
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.popen.assert_not_called()

    def test_inny_lock_w_bazie_bez_modulow(self):
        zapisz(self.zrodlo / "web" / "package-lock.json", '{"v": 2}\n')
        commit(self.zrodlo, "nowy lock")                          # node_modules w zrodle pasuja do v2
        self.paczka("ZAD-1", Baza=self.hash1)                    # baza z lockiem v1
        self.po_limicie_czekania_na_moduly("ZAD-1")              # bez tego relay czekalby na moduly 30 min
        self.relay()
        self.assertEqual(self.paczki_rozmow(), [["ZAD-1"]])
        self.assertFalse((self.lane / "prace" / "ZAD-1" / "repo" / "web" / "node_modules").exists())
        self.assertFalse(self.baza("ZAD-1")["testy_dostepne"])
        self.assertEqual(self.baza("ZAD-1")["moduly"], {"web/node_modules": "brak"})
        self.popen.assert_not_called()


class TestMigawka(BazaTestu):
    def test_migawka_z_porownaj_w_pasie(self):
        zapisz(self.zrodlo / "src" / "app.py", "print('app 2')\n")
        hash2 = commit(self.zrodlo, "drugi")
        cel = self.pas / "prace" / "X" / "repo"
        pliki, sekrety = eksport.zbuduj_migawke(self.zrodlo, hash2, cel, ["jobs/bank/"], self.pas, porownaj=self.hash1)
        self.assertEqual(sekrety, [])
        self.assertEqual(git("diff", "--name-only", "HEAD~1", "HEAD", cwd=cel), "src/app.py")
        self.assertFalse(cel.with_name("repo.tar.tmp").exists())

    def test_blad_git_usuwa_cel(self):
        cel = self.pas / "prace" / "X" / "repo"
        with self.assertRaises(RuntimeError):
            eksport.zbuduj_migawke(self.zrodlo, "0" * 40, cel, [], self.pas)
        self.assertFalse(cel.exists())
        self.assertFalse(cel.with_name("repo.tar.tmp").exists())


class TestTestyBaza(unittest.TestCase):
    def test_parsowanie(self):
        import testy_baza
        tsc = ("lib/a.ts(12,3): error TS2307: Cannot find module './x'.\n"
               "lib/a.ts(40,3): error TS2307: Cannot find module './x'.\n"
               "  ciag dalszy\nFound 2 errors.\n")
        self.assertEqual(testy_baza.bledy_tsc(tsc), ["lib/a.ts: TS2307: Cannot find module './x'."])
        kat = os.path.abspath("web")
        raport = {"testResults": [
            {"name": os.path.join(kat, "a.test.ts"), "status": "failed",
             "assertionResults": [{"status": "failed", "fullName": "A dziala"}, {"status": "passed"}]},
            {"name": os.path.join(kat, "b.test.ts"), "status": "passed", "assertionResults": []}]}
        pliki, testy = testy_baza.bledy_vitest(raport, kat)
        self.assertEqual(pliki, ["a.test.ts"])
        self.assertEqual(testy, [{"plik": "a.test.ts", "test": "A dziala"}])


if __name__ == "__main__":
    unittest.main()
