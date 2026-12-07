"""Testy odbior_auto.py oraz integracji z relay_antigravity.py i odbior.py.

Wszystko na tymczasowych repozytoriach git, bez sieci, z bramka udawana poleceniami Pythona.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import eksport  # noqa: E402
import odbior  # noqa: E402
import odbior_auto  # noqa: E402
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
print(json.dumps({"ok": True}))
'''


def _chmod(func, sciezka, _exc):
    os.chmod(sciezka, stat.S_IWRITE)
    func(sciezka)


def git(*args, cwd):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def zapisz(sciezka, tekst="x\n"):
    sciezka = Path(sciezka)
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    sciezka.write_text(tekst, encoding="utf-8")


def commit(zrodlo, komunikat):
    git("add", "-A", cwd=zrodlo)
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", komunikat, cwd=zrodlo)
    return git("rev-parse", "HEAD", cwd=zrodlo)


def migawka(katalog):
    wynik = set()
    for rodzic, dirs, pliki in os.walk(katalog):
        for n in dirs:
            wynik.add((os.path.relpath(os.path.join(rodzic, n), katalog), None))
        for n in pliki:
            p = os.path.join(rodzic, n)
            wynik.add((os.path.relpath(p, katalog), os.path.getsize(p)))
    return wynik


def znajdz_id(los_trafiony):
    """Zwraca deterministyczne ID paczki z sha1(ID) % 5 == 0 (albo != 0)."""
    for n in range(100, 500):
        kandydat = f"ZAD-{n}"
        traf = int(hashlib.sha1(kandydat.encode("utf-8")).hexdigest(), 16) % 5 == 0
        if traf == los_trafiony:
            return kandydat
    raise AssertionError("nie znaleziono ID")


ID_BEZ_LOSU = znajdz_id(False)
ID_Z_LOSEM = znajdz_id(True)


class BazaAuto(unittest.TestCase):
    AGENT = "agent_0015"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="auto_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, onexc=_chmod)
        # powtorzenie oblanego polecenia bramki bez prawdziwego czekania 30 s
        czekanie = mock.patch.object(odbior_auto, "CZEKAJ_PRZED_POWTORZENIEM_S", 0)
        czekanie.start()
        self.addCleanup(czekanie.stop)

        self.zrodlo = self.tmp / "zrodlo"
        self.zrodlo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.zrodlo)
        git("config", "user.name", "test", cwd=self.zrodlo)
        git("config", "user.email", "test@localhost", cwd=self.zrodlo)
        git("config", "core.autocrlf", "false", cwd=self.zrodlo)
        zapisz(self.zrodlo / ".gitignore", "node_modules/\n")
        zapisz(self.zrodlo / "README.md", "readme\n")
        zapisz(self.zrodlo / "web" / "app.py", "def wartosc():\n    return 1\n")
        zapisz(self.zrodlo / "web" / "helper.py", "H = 1\n")
        zapisz(self.zrodlo / "jobs" / "bank" / "tajny.py", "SEKRET_MODUL = 42\n")
        self.hash1 = commit(self.zrodlo, "pierwszy")

        self.korzen = self.tmp / "korzen"
        self.pas_dir = self.korzen / self.AGENT
        (self.pas_dir / "input").mkdir(parents=True)
        (self.pas_dir / "output").mkdir(parents=True)

        self.cwd_cli = self.tmp / "cwd"
        self.cwd_cli.mkdir()
        self.fake = self.tmp / "fake" / "fake_cli.py"
        zapisz(self.fake, FAKE_CLI)

        self.cfg = {
            "korzen": str(self.korzen),
            "zaczep_notatek": {"polecenie": [sys.executable, str(self.fake), "add_note"],
                               "katalog": str(self.cwd_cli), "aktor": "agent_0001"},
            "pasy": {
                self.AGENT: {
                    "zrodlo": str(self.zrodlo),
                    "galaz": "main",
                    "wyklucz": ["jobs/bank/"],
                    "bramka": {
                        "katalog": "web",
                        "polecenia": [[sys.executable, "-c", "import app; assert app.wartosc() == 2; print('OK_TEST')"]],
                        "timeout_min": 5,
                        "galaz_po_zielonej": True,
                        "limit_linii": 400,
                        "limit_plikow": 15,
                    },
                }
            },
        }
        self.cfg_plik = self.korzen / "_narzedzia" / "pasy.json"
        self.zapisz_cfg()

    def zapisz_cfg(self):
        zapisz(self.cfg_plik, json.dumps(self.cfg, indent=2))

    def dodaj_odebrane(self, ile=3):
        """Dodaje `ile` wczesniejszych folderow wyniku z ODBIOR.md, zeby pas nie byl w kalibracji pierwszych 3."""
        for i in range(1, ile + 1):
            d = self.pas_dir / "output" / f"ZAD-OLD-{i}_2026-11-20"
            zapisz(d / "DONE.json", json.dumps({"id": f"ZAD-OLD-{i}", "status": "ok", "podsumowanie": "stara"}))
            zapisz(d / "AUTO.json", json.dumps({"id": f"ZAD-OLD-{i}", "bramka": "zielona", "poziom": "B"}))
            zapisz(d / "ODBIOR.md", "przyjeta: tak\n")

    def zrob_patch(self, zmiany, baza=None):
        """Buduje prawdziwy git diff z tymczasowej kopii (bez wykluczen zrodla, jak u modelu)."""
        rob = self.tmp / f"patch_rob_{time.time_ns()}"
        wyklucz = self.cfg["pasy"][self.AGENT].get("wyklucz", [])
        eksport.zbuduj_migawke(self.zrodlo, baza or self.hash1, rob, wyklucz, self.tmp)
        try:
            for rel, tresc in zmiany.items():
                cel = rob / rel
                if tresc is None:
                    cel.unlink()
                else:
                    zapisz(cel, tresc)
            git("add", "-A", cwd=rob)
            r = subprocess.run(
                ["git", "diff", "--cached", "--binary"],
                cwd=rob,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            return r.stdout
        finally:
            shutil.rmtree(rob, onexc=_chmod)

    def paczka_md(self, id_, dozwolone=("web/...",), ryzyko=None, typ="kod", bez_sekcji=False):
        linie = [f"# Paczka {id_}", "", f"- **Typ:** {typ}"]
        if ryzyko:
            linie.append(f"- **Ryzyko:** {ryzyko}")
        linie.append("")
        if not bez_sekcji:
            linie.append("## Zakres zmian")
            linie.append("- Wolno zmieniać lub dodawać:")
            for sc in dozwolone:
                linie.append(f"  - `{sc}`")
            linie.append("- Nie wolno ruszać:")
            linie.append("  - wszystko poza powyższym;")
            linie.append("  - `package.json`")
            linie.append("")
        zapisz(self.pas_dir / "input" / id_ / "PACZKA.md", "\n".join(linie) + "\n")

    def utworz_wynik(self, id_, patch=None, status="ok", model="gemini-4-neon-high",
                     baza=..., podsumowanie="Zmiana w web/app.py", data="2026-11-26"):
        folder = self.pas_dir / "output" / f"{id_}_{data}"
        folder.mkdir(parents=True, exist_ok=True)
        done = {
            "id": id_,
            "status": status,
            "podsumowanie": podsumowanie,
            "model": model,
            "baza": self.hash1 if baza is ... else baza,
            "start": "2026-11-26T10:00:00+01:00",
            "koniec": "2026-11-26T10:05:00+01:00",
        }
        zapisz(folder / "DONE.json", json.dumps(done))
        if patch is not None:
            zapisz(folder / "zmiany.patch", patch)
        return folder

    def uruchom_auto(self, *extra):
        return odbior_auto.main(["--config", str(self.cfg_plik), "--pas", self.AGENT, *extra])

    def wczytaj_auto(self, folder):
        return json.loads((Path(folder) / "AUTO.json").read_text(encoding="utf-8"))

    def sprawdz_czysto(self, id_, folder):
        self.assertFalse((self.korzen / "_bramki" / self.AGENT / id_).exists())
        self.assertFalse((self.pas_dir / "bramka").exists())
        self.assertFalse((Path(folder) / "AUTO_trwa").exists())
        wt = git("worktree", "list", "--porcelain", cwd=self.zrodlo)
        linie_wt = [l for l in wt.splitlines() if l.startswith("worktree ")]
        self.assertEqual(len(linie_wt), 1, f"zostaly worktree: {wt}")


class TestOdbiorAuto(BazaAuto):
    # 1. zielona bramka
    def test_01_zielona_bramka_kompletna(self):
        self.dodaj_odebrane(3)
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/app.py",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch, podsumowanie="Podniesiono wartosc z 1 na 2")

        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(id_, folder)

        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["id"], id_)
        self.assertEqual(auto["baza"], self.hash1)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["poziom"], "A")
        self.assertEqual(auto["powody"], [])
        self.assertEqual(auto["galaz"], f"gemini-{id_}")
        self.assertTrue(auto["commit"])
        self.assertIn("start", auto)
        self.assertIn("koniec", auto)
        self.assertEqual(len(auto["polecenia"]), 1)
        self.assertEqual(auto["polecenia"][0]["kod"], 0)
        self.assertEqual(auto["patch"]["plikow"], 1)
        self.assertEqual(auto["patch"]["dodane"], 1)
        self.assertEqual(auto["patch"]["usuniete"], 1)
        self.assertEqual(auto["patch"]["poza_zakresem"], [])
        self.assertEqual(auto["patch"]["zakazane"], [])
        self.assertFalse(auto["patch"]["zakres_nieczytelny"])

        # galaz istnieje w zrodle i ma zmiane z patcha, autora oraz opis commita
        self.assertEqual(git("rev-parse", f"gemini-{id_}", cwd=self.zrodlo), auto["commit"])
        self.assertIn("return 2", git("show", f"gemini-{id_}:web/app.py", cwd=self.zrodlo))
        self.assertEqual(git("log", "-1", "--format=%an <%ae>", f"gemini-{id_}", cwd=self.zrodlo),
                         "gemini_lane <gemini-lane@localhost>")
        self.assertEqual(
            git("log", "-1", "--format=%s", f"gemini-{id_}", cwd=self.zrodlo),
            f"{id_}: Podniesiono wartosc z 1 na 2 (Gemini, baza {self.hash1[:10]})",
        )
        # bramka.log ma wyjscie polecenia
        self.assertIn("OK_TEST", (folder / "bramka.log").read_text(encoding="utf-8"))
        # ODBIOR_szkic.md ma dokladnie 6 linii
        szkic = (folder / "ODBIOR_szkic.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(szkic, [
            "przyjeta:",
            "poziom: A",
            "bramka: zielona",
            f"galaz: gemini-{id_}",
            "min_odbioru:",
            "uwagi:",
        ])
        self.assertFalse((self.korzen / "_logi" / "bramka.lock").exists())

    def test_01b_pierwsze_3_paczki_i_los_daja_poziom_B(self):
        # bez 3 wczesniejszych ODBIOR.md -> pierwsza paczka dostaje B
        id1 = ID_BEZ_LOSU
        self.paczka_md(id1, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        f1 = self.utworz_wynik(id1, patch=patch)
        self.assertEqual(self.uruchom_auto("--wynik", f1.name), 0)
        a1 = self.wczytaj_auto(f1)
        self.assertEqual(a1["bramka"], "zielona")
        self.assertEqual(a1["poziom"], "B")
        self.assertTrue(any("pierwsze_paczki" in p for p in a1["powody"]))
        self.sprawdz_czysto(id1, f1)

        # po 3 ODBIOR.md, ale z ID trafiajacym w sha1 % 5 == 0 -> losowa kontrola (B)
        self.dodaj_odebrane(3)
        id2 = ID_Z_LOSEM
        self.paczka_md(id2, dozwolone=("web/...",))
        f2 = self.utworz_wynik(id2, patch=patch)
        self.assertEqual(self.uruchom_auto("--wynik", f2.name), 0)
        a2 = self.wczytaj_auto(f2)
        self.assertEqual(a2["bramka"], "zielona")
        self.assertEqual(a2["poziom"], "B")
        self.assertIn("losowa_kontrola", a2["powody"])
        self.sprawdz_czysto(id2, f2)

    # 2. czerwona bramka
    def test_02_czerwona_bramka(self):
        self.dodaj_odebrane(3)
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", "import sys; print('BLAD_TESTU_XYZ'); sys.exit(1)"],
            [sys.executable, "-c", "print('DRUGIE_NIE_POWINNO_SIE_URUCHOMIC')"],
        ]
        self.zapisz_cfg()
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(id_, folder)

        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "czerwona")
        self.assertEqual(auto["poziom"], "zwrot")
        self.assertIsNone(auto["galaz"])
        self.assertIsNone(auto["commit"])
        self.assertEqual(len(auto["polecenia"]), 1)
        self.assertEqual(auto["polecenia"][0]["kod"], 1)
        bramka_log = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertIn("BLAD_TESTU_XYZ", bramka_log)
        self.assertNotIn("DRUGIE_NIE_POWINNO_SIE_URUCHOMIC", bramka_log)
        self.assertEqual(git("branch", "--list", f"gemini-{id_}", cwd=self.zrodlo), "")

    # 3. patch, ktory sie nie naklada
    def test_03_patch_sie_nie_naklada(self):
        self.dodaj_odebrane(3)
        slad = self.tmp / "nie_powinien_istniec.txt"
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", f"open({str(slad)!r}, 'w').write('x')"],
        ]
        self.zapisz_cfg()
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        zly_patch = (
            "diff --git a/web/app.py b/web/app.py\n"
            "--- a/web/app.py\n"
            "+++ b/web/app.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-nieistniejaca linia\n"
            "+inna linia\n"
        )
        folder = self.utworz_wynik(id_, patch=zly_patch)

        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(id_, folder)

        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "czerwona")
        self.assertEqual(auto["powod"], "patch_sie_nie_naklada")
        self.assertEqual(auto["poziom"], "zwrot")
        self.assertEqual(auto["polecenia"], [])
        self.assertIsNone(auto["galaz"])
        self.assertFalse(slad.exists())

    # 4. plik zakazany -> C; poza zakresem -> B; przekroczony limit linii -> B
    def test_04_poziomy_zakazane_poza_zakresem_limit_linii(self):
        self.dodaj_odebrane(3)
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [[sys.executable, "-c", "print('ok')"]]
        self.cfg["pasy"][self.AGENT]["bramka"]["limit_linii"] = 10
        self.cfg["pasy"][self.AGENT]["bramka"]["limit_plikow"] = 2
        self.zapisz_cfg()

        # 4a: plik zakazany (package.json) -> poziom C
        id_c = ID_BEZ_LOSU
        self.paczka_md(id_c, dozwolone=("web/...",))
        p_zak = self.zrob_patch({"web/package.json": '{"name":"x"}\n'})
        f_c = self.utworz_wynik(id_c, patch=p_zak)
        self.assertEqual(self.uruchom_auto("--wynik", f_c.name), 0)
        a_c = self.wczytaj_auto(f_c)
        self.assertEqual(a_c["bramka"], "wstrzymana")
        self.assertEqual(a_c["polecenia"], [])
        self.assertIsNone(a_c["galaz"])
        self.assertEqual(a_c["poziom"], "C")
        self.assertEqual(a_c["patch"]["zakazane"], ["web/package.json"])
        self.sprawdz_czysto(id_c, f_c)

        # 4b: ryzyko krytyczne w PACZKA.md -> poziom C
        id_ryz = "ZAD-201"
        while int(hashlib.sha1(id_ryz.encode()).hexdigest(), 16) % 5 == 0:
            id_ryz += "a"
        self.paczka_md(id_ryz, dozwolone=("web/...",), ryzyko="krytyczne")
        p_ok = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        f_ryz = self.utworz_wynik(id_ryz, patch=p_ok)
        self.assertEqual(self.uruchom_auto("--wynik", f_ryz.name), 0)
        a_ryz = self.wczytaj_auto(f_ryz)
        self.assertEqual(a_ryz["poziom"], "C")
        self.assertIn("ryzyko_krytyczne", a_ryz["powody"])
        self.sprawdz_czysto(id_ryz, f_ryz)

        # 4c: plik poza zakresem -> poziom B
        id_poza = "ZAD-202"
        while int(hashlib.sha1(id_poza.encode()).hexdigest(), 16) % 5 == 0:
            id_poza += "a"
        self.paczka_md(id_poza, dozwolone=("web/app.py",))
        p_poza = self.zrob_patch({"web/helper.py": "H = 2\n"})
        f_poza = self.utworz_wynik(id_poza, patch=p_poza)
        self.assertEqual(self.uruchom_auto("--wynik", f_poza.name), 0)
        a_poza = self.wczytaj_auto(f_poza)
        self.assertEqual(a_poza["bramka"], "zielona")
        self.assertEqual(a_poza["poziom"], "B")
        self.assertEqual(a_poza["patch"]["poza_zakresem"], ["web/helper.py"])
        self.sprawdz_czysto(id_poza, f_poza)

        # 4d: przekroczony limit linii -> poziom B
        id_lim = "ZAD-203"
        while int(hashlib.sha1(id_lim.encode()).hexdigest(), 16) % 5 == 0:
            id_lim += "a"
        self.paczka_md(id_lim, dozwolone=("web/...",))
        duzo = "".join(f"x{i} = {i}\n" for i in range(15))
        p_lim = self.zrob_patch({"web/app.py": duzo})
        f_lim = self.utworz_wynik(id_lim, patch=p_lim)
        self.assertEqual(self.uruchom_auto("--wynik", f_lim.name), 0)
        a_lim = self.wczytaj_auto(f_lim)
        self.assertEqual(a_lim["bramka"], "zielona")
        self.assertEqual(a_lim["poziom"], "B")
        self.assertTrue(any(p.startswith("limit_linii:") for p in a_lim["powody"]))
        self.sprawdz_czysto(id_lim, f_lim)

        # 4e: wzorce plikow zakazanych oraz nieczytelny zakres zmian
        for zak in (".env", "web/.env.local", ".github/workflows/ci.yml",
                    "scripts/deploy.ps1", "tools/install.py", "web/vitest.setup.ts",
                    "app.config.json", "app.config.local.json", "web/yarn.lock", "pnpm-lock.yaml"):
            self.assertTrue(odbior_auto.jest_zakazany(zak), zak)
        for ok in ("web/app.py", "cli/app.mjs", "web/lib/lock.ts"):
            self.assertFalse(odbior_auto.jest_zakazany(ok), ok)

        id_bez = "ZAD-204"
        while int(hashlib.sha1(id_bez.encode()).hexdigest(), 16) % 5 == 0:
            id_bez += "a"
        self.paczka_md(id_bez, bez_sekcji=True)
        f_bez = self.utworz_wynik(id_bez, patch=p_ok)
        self.assertEqual(self.uruchom_auto("--wynik", f_bez.name), 0)
        a_bez = self.wczytaj_auto(f_bez)
        self.assertTrue(a_bez["patch"]["zakres_nieczytelny"])
        self.assertEqual(a_bez["patch"]["poza_zakresem"], [])
        self.sprawdz_czysto(id_bez, f_bez)

    # 5. nie_dotyczy
    def test_05_nie_dotyczy_wszystkie_przypadki(self):
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        f_blok = self.utworz_wynik("ZAD-501", patch=patch, status="blokada")
        f_relay = self.utworz_wynik("ZAD-502", patch=None, status="blokada", model="relay", baza=None)
        self.paczka_md("ZAD-503", typ="recenzja")
        f_rec = self.utworz_wynik("ZAD-503", patch=patch, status="ok")
        f_pusty = self.utworz_wynik("ZAD-504", patch="   \n", status="ok")
        f_brak = self.utworz_wynik("ZAD-505", patch=None, status="ok")

        self.assertEqual(self.uruchom_auto(), 0)
        for folder, oczekiwany_fragment in (
            (f_blok, "status_blokada"),
            (f_relay, "odmowa_relaya"),
            (f_rec, "typ_recenzja"),
            (f_pusty, "pusty_patch"),
            (f_brak, "brak_patcha"),
        ):
            a = self.wczytaj_auto(folder)
            self.assertEqual(a["bramka"], "nie_dotyczy", folder.name)
            self.assertEqual(a["powod"], oczekiwany_fragment, folder.name)
            self.assertEqual(a["polecenia"], [])
            self.assertIsNone(a["galaz"])
            self.assertFalse((folder / "AUTO_trwa").exists())

        # pas bez klucza bramka
        del self.cfg["pasy"][self.AGENT]["bramka"]
        self.zapisz_cfg()
        f_bez_br = self.utworz_wynik("ZAD-506", patch=patch, status="ok")
        self.assertEqual(self.uruchom_auto("--wynik", f_bez_br.name), 0)
        a_bez = self.wczytaj_auto(f_bez_br)
        self.assertEqual(a_bez["bramka"], "nie_dotyczy")
        self.assertEqual(a_bez["powod"], "brak_konfiguracji_bramki")

    # 6. bramka widzi modul wyciety z kopii modelu
    def test_06_bramka_widzi_modul_wyciety_z_kopii_modelu(self):
        self.dodaj_odebrane(3)
        # w kopii modelu (wyklucz=["jobs/bank/"]) nie ma jobs/bank/tajny.py; w pelnym repo jest
        sprawdz_cmd = [
            sys.executable, "-c",
            "import pathlib, sys; "
            "p = pathlib.Path('..') / 'jobs' / 'bank' / 'tajny.py'; "
            "assert p.is_file(), 'brak wykluczonego modulu'; "
            "assert 'SEKRET_MODUL = 42' in p.read_text(encoding='utf-8'); "
            "import app; assert app.wartosc() == 2; "
            "print('PELNE_REPO_OK')",
        ]
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [sprawdz_cmd]
        self.zapisz_cfg()

        # potwierdzamy, ze kopia modelu nie ma tego pliku
        kopia_modelu = self.pas_dir / "prace" / ID_BEZ_LOSU / "repo"
        eksport.zbuduj_migawke(self.zrodlo, self.hash1, kopia_modelu, ["jobs/bank/"], self.pas_dir)
        self.assertFalse((kopia_modelu / "jobs" / "bank" / "tajny.py").exists())
        # dla testu tez: baza pobrana z prace/<ID>/BAZA.json gdy w DONE.json jest None
        zapisz(self.pas_dir / "prace" / ID_BEZ_LOSU / "BAZA.json",
               json.dumps({"hash": self.hash1, "typ": "kod"}))

        self.paczka_md(ID_BEZ_LOSU, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(ID_BEZ_LOSU, patch=patch, baza=None)

        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(ID_BEZ_LOSU, folder)
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["baza"], self.hash1)
        self.assertIn("PELNE_REPO_OK", (folder / "bramka.log").read_text(encoding="utf-8"))

    # 7. blokada zajeta i martwa blokada przejeta
    def test_07_blokada_zajeta_i_martwa(self):
        self.dodaj_odebrane(3)
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        lock = self.korzen / "_logi" / "bramka.lock"
        zapisz(lock, "99999")
        self.assertEqual(self.uruchom_auto(), 0)
        self.assertFalse((folder / "AUTO.json").exists())
        self.assertTrue(lock.exists())

        # postarzamy blokade ponad 90 minut -> przejeta
        stare = time.time() - 95 * 60
        os.utime(lock, (stare, stare))
        self.assertEqual(self.uruchom_auto(), 0)
        self.assertTrue((folder / "AUTO.json").is_file())
        self.assertEqual(self.wczytaj_auto(folder)["bramka"], "zielona")
        self.assertFalse(lock.exists())
        self.sprawdz_czysto(id_, folder)

    # 8. wyjatek w srodku
    def test_08_wyjatek_w_srodku_sprzata_i_zapisuje_blad(self):
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        with mock.patch.object(odbior_auto, "uruchom_polecenia_bramki",
                               side_effect=RuntimeError("boom wewnetrzny")):
            self.assertEqual(self.uruchom_auto(), 0)

        self.sprawdz_czysto(id_, folder)
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "blad")
        self.assertEqual(auto["poziom"], "zwrot")
        self.assertIn("RuntimeError: boom wewnetrzny", auto["powod"])
        self.assertIsNone(auto["galaz"])

    # 9. zajeta nazwa galezi daje gemini-<ID>-2
    def test_09_zajeta_nazwa_galezi_daje_numer_2(self):
        self.dodaj_odebrane(3)
        id_ = ID_BEZ_LOSU
        git("branch", f"gemini-{id_}", self.hash1, cwd=self.zrodlo)
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(id_, folder)
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["galaz"], f"gemini-{id_}-2")
        self.assertEqual(git("rev-parse", f"gemini-{id_}-2", cwd=self.zrodlo), auto["commit"])

    # 10. --dry-run niczego nie zmienia
    def test_10_dry_run_niczego_nie_zmienia(self):
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)
        przed = migawka(self.korzen)
        galezie_przed = git("branch", "--list", cwd=self.zrodlo)

        self.assertEqual(self.uruchom_auto("--dry-run"), 0)
        self.assertEqual(migawka(self.korzen), przed)
        self.assertEqual(git("branch", "--list", cwd=self.zrodlo), galezie_przed)
        self.sprawdz_czysto(id_, folder)

    # 11. relay uruchamia automat w tle dokladnie wtedy, gdy trzeba
    def test_11_relay_uruchamia_automat_dokladnie_kiedy_trzeba(self):
        # ten test liczy tylko starty automatu bramki; odbior skryptem ma wlasny test (test_odbior_skrypt.py)
        p_odb = mock.patch.object(relay, "uruchom_odbior_jesli_trzeba", lambda *a, **k: False)
        p_odb.start()
        self.addCleanup(p_odb.stop)
        with mock.patch.object(relay, "KORZEN", self.korzen), \
             mock.patch.object(relay, "PROMPT", KOD / "prompt_antigravity.md"), \
             mock.patch.object(relay, "PASY", self.cfg_plik), \
             mock.patch.object(relay, "ROZMOWY_DB", self.tmp / "conv"), \
             mock.patch.object(relay, "znajdz_agentapi", lambda: "agentapi"), \
             mock.patch.object(eksport, "uruchom_w_tle") as popen:
            # brak wynikow w output -> nie uruchamia
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            popen.assert_not_called()

            # jest wynik z DONE.json bez AUTO.json, brak nowych paczek w input -> uruchamia
            f1 = self.utworz_wynik("ZAD-601", patch="x")
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(popen.call_count, 1)
            cmd = popen.call_args[0][0]
            self.assertIn("odbior_auto.py", cmd[2])
            self.assertIn("--config", cmd)
            self.assertEqual(cmd[cmd.index("--pas") + 1], self.AGENT)

            # w --dry-run tylko log, bez uruchomienia
            self.assertEqual(relay.main(["--agent", self.AGENT, "--dry-run"]), 0)
            self.assertEqual(popen.call_count, 1)

            # swiezy AUTO_trwa -> nie uruchamia
            zapisz(f1 / "AUTO_trwa", "teraz\n")
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(popen.call_count, 1)

            # stary AUTO_trwa (> 90 min) -> uruchamia
            stare = time.time() - 95 * 60
            os.utime(f1 / "AUTO_trwa", (stare, stare))
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(popen.call_count, 2)
            (f1 / "AUTO_trwa").unlink()

            # brak wolnych miejsc (paczka w toku w output i gotowa paczka w input) -> dalej uruchamia automat
            (self.pas_dir / "output" / "ZAD-602_2026-11-26").mkdir()
            zapisz(self.pas_dir / "input" / "ZAD-603" / "PACZKA.md", "# P\n")
            zapisz(self.pas_dir / "input" / "ZAD-603" / "GOTOWA", "")
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(popen.call_count, 3)

            # po pojawieniu sie AUTO.json -> nie uruchamia
            zapisz(f1 / "AUTO.json", json.dumps({"bramka": "zielona"}))
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(popen.call_count, 3)

            # pas bez klucza bramka -> nie uruchamia nawet bez AUTO.json
            (f1 / "AUTO.json").unlink()
            del self.cfg["pasy"][self.AGENT]["bramka"]
            self.zapisz_cfg()
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(popen.call_count, 3)

    # 12. odbior.py czeka na AUTO.json, a po 45 minutach zglasza bez niego
    def test_12_odbior_czeka_na_auto_i_po_45_min_zglasza_bez(self):
        def wywolania():
            plik = self.fake.parent / "wywolania.jsonl"
            if not plik.exists():
                return []
            return [json.loads(l) for l in plik.read_text(encoding="utf-8").splitlines()]

        def nowe():
            plik = self.korzen / "_nowe.json"
            return json.loads(plik.read_text(encoding="utf-8")) if plik.exists() else []

        # swiezy DONE.json bez AUTO.json -> odbior czeka
        f1 = self.utworz_wynik("ZAD-701", patch="x", podsumowanie="Pierwsza paczka")
        self.assertEqual(odbior.main(["--config", str(self.cfg_plik)]), 0)
        self.assertEqual(wywolania(), [])
        self.assertEqual(nowe(), [])

        # pojawia sie AUTO.json -> odbior zglasza z polami bramka, poziom, galaz
        zapisz(f1 / "AUTO.json", json.dumps({
            "id": "ZAD-701",
            "bramka": "zielona",
            "poziom": "A",
            "galaz": "gemini-ZAD-701",
        }))
        self.assertEqual(odbior.main(["--config", str(self.cfg_plik)]), 0)
        wyw = wywolania()
        self.assertEqual(len(wyw), 1)
        tekst = wyw[0]["json"]["text"]
        self.assertIn("bramka: zielona", tekst)
        self.assertIn("poziom: A", tekst)
        self.assertIn("galaz: gemini-ZAD-701", tekst)
        wpisy = nowe()
        self.assertEqual(len(wpisy), 1)
        self.assertEqual((wpisy[0]["bramka"], wpisy[0]["poziom"], wpisy[0]["galaz"]),
                         ("zielona", "A", "gemini-ZAD-701"))

        # drugi wynik bez AUTO.json, ale DONE.json starszy niz 45 min -> zglasza bez niego
        f2 = self.utworz_wynik("ZAD-702", patch="x", podsumowanie="Stara bez auto")
        stare = time.time() - 46 * 60
        os.utime(f2 / "DONE.json", (stare, stare))
        self.assertEqual(odbior.main(["--config", str(self.cfg_plik)]), 0)
        self.assertEqual(len(wywolania()), 2)
        self.assertEqual(wywolania()[1]["json"]["id"], "ZAD-702")
        wpisy = nowe()
        self.assertEqual(len(wpisy), 2)
        self.assertEqual(wpisy[1]["task"], "ZAD-702")
        self.assertNotIn("bramka", wpisy[1])

    def test_13_brak_modulow_i_nieznana_baza_i_skrypt_izolowany(self):
        # nieznana baza -> blad
        f_bad = self.utworz_wynik("ZAD-801", patch="diff --git a/x b/x\n", baza="deadbeef" * 5)
        self.assertEqual(self.uruchom_auto("--wynik", f_bad.name), 0)
        a_bad = self.wczytaj_auto(f_bad)
        self.assertEqual(a_bad["bramka"], "blad")
        self.assertEqual(a_bad["powod"], "nieznana_baza")
        self.assertEqual(a_bad["poziom"], "zwrot")

        # brak modulow -> blad / brak_modulow
        self.cfg["pasy"][self.AGENT]["moduly"] = ["web/node_modules"]
        self.zapisz_cfg()
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        f_mod = self.utworz_wynik("ZAD-802", patch=patch)
        self.assertEqual(self.uruchom_auto("--wynik", f_mod.name), 0)
        a_mod = self.wczytaj_auto(f_mod)
        self.assertEqual(a_mod["bramka"], "blad")
        self.assertEqual(a_mod["powod"], "brak_modulow")
        self.sprawdz_czysto("ZAD-802", f_mod)

        # uruchomienie jako izolowany skrypt python -I
        del self.cfg["pasy"][self.AGENT]["moduly"]
        self.zapisz_cfg()
        self.dodaj_odebrane(3)
        self.paczka_md(ID_BEZ_LOSU, dozwolone=("web/...",))
        f_iso = self.utworz_wynik(ID_BEZ_LOSU, patch=patch)
        r = subprocess.run(
            [sys.executable, "-I", str(KOD / "odbior_auto.py"),
             "--config", str(self.cfg_plik), "--pas", self.AGENT, "--wynik", f_iso.name],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.wczytaj_auto(f_iso)["bramka"], "zielona")
        self.sprawdz_czysto(ID_BEZ_LOSU, f_iso)

    def test_14_auto_trwa_limit_plikow_i_parsowanie_zakresu(self):
        # parsowanie PACZKA.md ze wstawkami kodu w odwrotnych apostrofach (wzor ZAD-997)
        tekst = (
            "# Paczka ZAD-997\n\n"
            "## Zakres zmian\n"
            "- Wolno zmieniać lub dodawać:\n"
            "  - `cli/app.mjs`: jedna linia `    failIfRefused(tres)` po `fetch`.\n"
            "  - `web/lib/__tests__/cli-tasks-refused.test.ts` (nowy plik).\n"
            "- Nie wolno ruszać:\n"
            "  - `package.json`\n"
        )
        pref = odbior_auto.dozwolone_prefiksy(tekst)
        self.assertEqual(pref, [("cli/app.mjs", False),
                                ("web/lib/__tests__/cli-tasks-refused.test.ts", False)])

        # AUTO_trwa swiezy pomijany, przeterminowany przetwarzany + przekroczony limit_plikow -> B
        self.dodaj_odebrane(3)
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [[sys.executable, "-c", "print('ok')"]]
        self.cfg["pasy"][self.AGENT]["bramka"]["limit_plikow"] = 1
        self.zapisz_cfg()
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n", "web/helper.py": "H = 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)
        zapisz(folder / "AUTO_trwa", "aktywny\n")
        self.assertEqual(self.uruchom_auto(), 0)
        self.assertFalse((folder / "AUTO.json").exists())

        stare = time.time() - 95 * 60
        os.utime(folder / "AUTO_trwa", (stare, stare))
        self.assertEqual(self.uruchom_auto(), 0)
        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "zielona")
        self.assertEqual(a["poziom"], "B")
        self.assertTrue(any(p.startswith("limit_plikow:") for p in a["powody"]))
        self.sprawdz_czysto(id_, folder)


if __name__ == "__main__":
    unittest.main()
