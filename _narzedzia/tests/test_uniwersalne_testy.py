"""Testy uniwersalnych testow pasa, obiektowych polecen bramki i modelu domyslnego wg typu."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import czekaj  # noqa: E402
import eksport  # noqa: E402
import odbior_auto  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import zlec  # noqa: E402
from test_auto import BazaAuto, ID_BEZ_LOSU  # noqa: E402
from test_pas import RelayTestu, commit, zapisz  # noqa: E402


class TestInstrukcjaTestyPasa(RelayTestu):
    """Punkt 1: generowanie kroku 3a w INSTRUKCJA.md wedlug testy.polecenia w pasy.json."""

    def test_pas_z_testy_polecenia_bez_wzorca(self):
        polecenia = [
            {
                "opis": "Pelne sprawdzenie aplikacji",
                "katalog": ".",
                "polecenie": "npm run check",
                "zakres": "calosc",
            },
            {
                "opis": "Testy pojedynczego pliku",
                "katalog": "pkg",
                "polecenie": "C:\\venv\\Scripts\\python.exe -m unittest {pliki}",
                "zakres": "pliki",
            },
        ]
        self.ustaw(testy={"polecenia": polecenia})
        self.paczka("ZAD-1", Typ="kod")
        self.assertEqual(self.relay(), 0)

        instr = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        self.assertIn("Pelne sprawdzenie aplikacji", instr)
        self.assertIn("katalog `.`, zakres `calosc`", instr)
        self.assertIn("`npm run check`", instr)
        self.assertIn("katalog `pkg`, zakres `pliki`", instr)
        self.assertIn("`C:\\venv\\Scripts\\python.exe -m unittest {pliki}`", instr)
        self.assertIn("porównanie po poleceniu bez części `{pliki}`", instr)
        # bez testy.katalog nie ma zasad o wzorcu TESTY_BAZA w kroku 3a
        krok_3a = relay.RE_KROK_3A.search(instr)
        self.assertIsNotNone(krok_3a)
        self.assertNotIn("TESTY_BAZA", krok_3a.group(0))
        self.assertNotIn("web\\node_modules", krok_3a.group(0))
        # bez moduly, ale z testy.polecenia -> testy_dostepne = True i brak uruchomienia testy_baza.py
        self.assertTrue(self.baza("ZAD-1")["testy_dostepne"])

    def test_pas_z_testy_polecenia_i_wzorcem_katalog(self):
        polecenia = [
            {
                "opis": "TypeScript",
                "katalog": "web",
                "polecenie": "npx --no-install tsc --noEmit --pretty false",
                "zakres": "calosc",
            },
            {
                "opis": "Testy jobow",
                "katalog": ".",
                "polecenie": "C:\\Tools\\python.exe -m unittest discover -s jobs -t jobs -p \"{pliki}\"",
                "zakres": "pliki",
            },
        ]
        self.ustaw(testy={"katalog": "web", "polecenia": polecenia})
        relay.tekst_promptu(self.AGENT, ["ZAD-1"], "gemini-4-neon-high", pas=self.pas_relay)
        instr = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        krok_3a = relay.RE_KROK_3A.search(instr).group(0)
        self.assertIn("npx --no-install tsc --noEmit --pretty false", krok_3a)
        self.assertIn("C:\\Tools\\python.exe -m unittest discover -s jobs -t jobs -p \"{pliki}\"", krok_3a)
        self.assertIn("TESTY_BAZA\\<hash z BAZA.json>\\", krok_3a)
        self.assertIn("stan.json", krok_3a)

    def test_pas_bez_testy_polecenia_zachowuje_stary_tekst_kroku_3a(self):
        self.ustaw(testy={"katalog": "web"})
        relay.tekst_promptu(self.AGENT, ["ZAD-1"], "gemini-4-neon-high", pas=self.pas_relay)
        instr = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        krok_3a = relay.RE_KROK_3A.search(instr).group(0)
        self.assertIn("istnieje `web\\node_modules` w kopii", krok_3a)
        self.assertIn("npx --no-install tsc --noEmit --pretty false", krok_3a)
        self.assertIn("npx --no-install vitest run <ścieżki plików testów>", krok_3a)
        self.assertIn("npx --no-install eslint <zmienione pliki>", krok_3a)

    def test_pas_bez_repozytorium_i_pas_bez_testow_mowi_testy_niedostepne(self):
        # 1) pas bez repozytorium
        self.ustaw()
        self.pas_relay = {"bez_repo": True}
        self.cfg["pasy"][self.AGENT] = self.pas_relay
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))
        self.paczka("ZAD-DOK", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        instr_bez_repo = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        krok_bez_repo = relay.RE_KROK_3A.search(instr_bez_repo).group(0)
        self.assertIn("testy niedostępne", krok_bez_repo)
        self.assertNotIn("npx --no-install", krok_bez_repo)

        # 2) pas z repozytorium, ale bez klucza testy
        self.ustaw()
        relay.tekst_promptu(self.AGENT, ["ZAD-2"], "gemini-4-neon-high", pas=self.pas_relay)
        instr_bez_testow = (self.lane / "INSTRUKCJA.md").read_text(encoding="utf-8")
        krok_bez_testow = relay.RE_KROK_3A.search(instr_bez_testow).group(0)
        self.assertIn("testy niedostępne", krok_bez_testow)
        self.assertNotIn("npx --no-install", krok_bez_testow)


class TestBramkaObiektowaIGdySciezki(BazaAuto):
    """Punkt 2: obiektowe polecenia bramki, wlasny katalog, gdy_sciezki i pola w AUTO.json."""

    def setUp(self):
        super().setUp()
        zapisz(self.zrodlo / "jobs" / "mail" / "__init__.py", "")
        zapisz(self.zrodlo / "jobs" / "mail" / "zadanie.py", "WYNIK = 1\n")
        zapisz(
            self.zrodlo / "jobs" / "mail" / "test_zadanie.py",
            "import unittest\nfrom mail import zadanie\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self): self.assertEqual(zadanie.WYNIK, 2)\n",
        )
        self.hash1 = commit(self.zrodlo, "dodano jobs/mail")
        self.dodaj_odebrane(3)

    def test_polecenie_obiektowe_w_swoim_katalogu_i_stara_forma_list(self):
        slad_web = self.tmp / "cwd_web.txt"
        slad_root = self.tmp / "cwd_root.txt"
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [
                sys.executable, "-c",
                f"import os, pathlib; pathlib.Path({str(slad_web)!r}).write_text(os.getcwd(), encoding='utf-8'); "
                "import app; assert app.wartosc() == 2; print('WEB_OK')",
            ],
            {
                "polecenie": [
                    sys.executable, "-c",
                    f"import os, pathlib; pathlib.Path({str(slad_root)!r}).write_text(os.getcwd(), encoding='utf-8'); "
                    "assert pathlib.Path('jobs/mail/zadanie.py').is_file(); print('ROOT_OK')",
                ],
                "katalog": ".",
            },
        ]
        self.zapisz_cfg()

        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        self.sprawdz_czysto(id_, folder)

        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(len(auto["polecenia"]), 2)
        self.assertEqual(auto["polecenia"][0]["katalog"], "web")
        self.assertIs(auto["polecenia"][0]["pominiete"], False)
        self.assertEqual(auto["polecenia"][0]["kod"], 0)
        self.assertEqual(auto["polecenia"][1]["katalog"], ".")
        self.assertIs(auto["polecenia"][1]["pominiete"], False)
        self.assertEqual(auto["polecenia"][1]["kod"], 0)

        self.assertEqual(Path(slad_web.read_text(encoding="utf-8")).name, "web")
        self.assertEqual(Path(slad_root.read_text(encoding="utf-8")).name, id_)
        log = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertIn("WEB_OK", log)
        self.assertIn("ROOT_OK", log)

    def test_gdy_sciezki_pomija_gdy_patch_nie_dotyka_sciezki(self):
        slad_jobs = self.tmp / "jobs_nie_rusza.txt"
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", "import app; assert app.wartosc() == 2; print('WEB_OK')"],
            {
                "polecenie": [
                    sys.executable, "-c",
                    f"import pathlib; pathlib.Path({str(slad_jobs)!r}).write_text('uruchomiono', encoding='utf-8')",
                ],
                "katalog": ".",
                "gdy_sciezki": ["jobs/"],
            },
        ]
        self.zapisz_cfg()

        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})
        folder = self.utworz_wynik(id_, patch=patch)

        self.assertEqual(self.uruchom_auto("--wynik", folder.name), 0)
        self.sprawdz_czysto(id_, folder)

        self.assertFalse(slad_jobs.exists())
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["poziom"], "A")
        self.assertEqual(len(auto["polecenia"]), 2)
        self.assertEqual(auto["polecenia"][0]["katalog"], "web")
        self.assertIs(auto["polecenia"][0]["pominiete"], False)

        wpis_pom = auto["polecenia"][1]
        self.assertEqual(wpis_pom["katalog"], ".")
        self.assertIs(wpis_pom["pominiete"], True)
        self.assertIn("pominiete (zmiana nie dotyczy jobs/)", wpis_pom["powod"])

        log = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertIn("pominiete (zmiana nie dotyczy jobs/)", log)

    def test_gdy_sciezki_uruchamia_gdy_patch_dotyka_sciezki_zielona_i_czerwona(self):
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            [sys.executable, "-c", "print('WEB_OK')"],
            {
                "polecenie": [
                    sys.executable, "-m", "unittest", "discover", "-s", "jobs", "-p", "test_*.py", "-t", "jobs",
                ],
                "katalog": ".",
                "gdy_sciezki": ["jobs/"],
            },
        ]
        self.zapisz_cfg()

        # 1) zmiana w jobs/mail/zadanie.py z poprawna wartoscia -> test przechodzi (zielona)
        id_ok = ID_BEZ_LOSU
        self.paczka_md(id_ok, dozwolone=("jobs/mail/...",))
        patch_ok = self.zrob_patch({"jobs/mail/zadanie.py": "WYNIK = 2\n"})
        f_ok = self.utworz_wynik(id_ok, patch=patch_ok)

        self.assertEqual(self.uruchom_auto("--wynik", f_ok.name), 0)
        self.sprawdz_czysto(id_ok, f_ok)
        a_ok = self.wczytaj_auto(f_ok)
        self.assertEqual(a_ok["bramka"], "zielona")
        self.assertEqual(a_ok["polecenia"][1]["katalog"], ".")
        self.assertIs(a_ok["polecenia"][1]["pominiete"], False)
        self.assertEqual(a_ok["polecenia"][1]["kod"], 0)
        self.assertIn("Ran 1 test", (f_ok / "bramka.log").read_text(encoding="utf-8"))

        # 2) zmiana w jobs/mail/zadanie.py psujaca test -> bramka czerwona
        id_bad = "ZAD-311"
        self.paczka_md(id_bad, dozwolone=("jobs/mail/...",))
        patch_bad = self.zrob_patch({"jobs/mail/zadanie.py": "WYNIK = 999\n"})
        f_bad = self.utworz_wynik(id_bad, patch=patch_bad)

        self.assertEqual(self.uruchom_auto("--wynik", f_bad.name), 0)
        self.sprawdz_czysto(id_bad, f_bad)
        a_bad = self.wczytaj_auto(f_bad)
        self.assertEqual(a_bad["bramka"], "czerwona")
        self.assertEqual(a_bad["poziom"], "zwrot")
        self.assertIs(a_bad["polecenia"][1]["pominiete"], False)
        self.assertNotEqual(a_bad["polecenia"][1]["kod"], 0)

    def test_zly_katalog_lub_zly_obiekt_polecenia_daje_blad(self):
        id_ = ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        patch = self.zrob_patch({"web/app.py": "def wartosc():\n    return 2\n"})

        # katalog uciekajacy poza kopie
        self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = [
            {"polecenie": [sys.executable, "-c", "print('x')"], "katalog": ".."},
        ]
        self.zapisz_cfg()
        f1 = self.utworz_wynik(id_, patch=patch)
        self.assertEqual(self.uruchom_auto("--wynik", f1.name), 0)
        self.assertEqual(self.wczytaj_auto(f1)["bramka"], "blad")
        self.assertIn("zly_katalog_bramki", self.wczytaj_auto(f1)["powod"])


class TestModelDomyslnyWedlugTypu(RelayTestu):
    """Punkt 3: model_domyslny w pasy.json (globalny i nadpisanie w pasie), limity pul i zlec.py."""

    def _ustaw_z_globalnym(self, model_domyslny=None, **pola_pasa):
        self.ustaw(**pola_pasa)
        if model_domyslny is not None:
            self.cfg["model_domyslny"] = model_domyslny
        else:
            self.cfg.pop("model_domyslny", None)
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))

    def test_globalny_model_domyslny_wedlug_typu(self):
        self._ustaw_z_globalnym(
            model_domyslny={"kod": "neon-high", "recenzja": "sonnet", "dokument": "neon-medium"},
            rownolegle=3,
        )
        self.paczka("ZAD-KOD", Typ="kod")
        self.paczka("ZAD-REC", Typ="recenzja")
        self.paczka("ZAD-DOK", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        modele = {r["tytul"].split()[-1]: r["model"] for r in self.rozmowy}
        self.assertEqual(modele, {
            "ZAD-KOD": "gemini-4-neon-high",
            "ZAD-REC": "claude-sonnet-5-5-high",
            "ZAD-DOK": "gemini-4-neon-medium",
        })

    def test_nadpisanie_model_domyslny_w_pasie(self):
        # nadpisanie w pasie: tylko dokument zmieniony na opus-high, reszta dziedziczona z globalnego
        self._ustaw_z_globalnym(
            model_domyslny={"kod": "neon-high", "recenzja": "sonnet", "dokument": "neon-medium"},
            rownolegle=3,
        )
        self.cfg["pasy"][self.AGENT]["model_domyslny"] = {"dokument": "opus-high"}
        zapisz(self.korzen / "_narzedzia" / "pasy.json", json.dumps(self.cfg))
        self.paczka("ZAD-K2", Typ="kod")
        self.paczka("ZAD-R2", Typ="recenzja")
        self.paczka("ZAD-D2", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        modele2 = {r["tytul"].split()[-1]: r["model"] for r in self.rozmowy}
        self.assertEqual(modele2, {
            "ZAD-K2": "gemini-4-neon-high",
            "ZAD-R2": "claude-sonnet-5-5-high",
            "ZAD-D2": "claude-opus-5-5-high",
        })

    def test_jawny_model_w_paczce_ma_pierwszenstwo(self):
        self._ustaw_z_globalnym(
            model_domyslny={"kod": "sonnet", "dokument": "neon-medium"},
            rownolegle=2,
        )
        self.paczka("ZAD-JAWNY", Typ="kod", Model="neon-xhigh")
        self.paczka("ZAD-DOM", Typ="kod")
        self.assertEqual(self.relay(), 0)
        modele = {r["tytul"].split()[-1]: r["model"] for r in self.rozmowy}
        self.assertEqual(modele, {
            "ZAD-JAWNY": "gemini-4-neon-xhigh",
            "ZAD-DOM": "claude-sonnet-5-5-high",
        })

    def test_brak_model_domyslny_daje_dotychczasowy_model(self):
        self._ustaw_z_globalnym(model_domyslny=None, rownolegle=2)
        self.paczka("ZAD-STARY-1", Typ="kod")
        self.paczka("ZAD-STARY-2", Typ="dokument")
        self.assertEqual(self.relay(), 0)
        self.assertEqual([r["model"] for r in self.rozmowy], ["gemini-4-neon-high", "gemini-4-neon-high"])

    def test_limity_pul_dzialaja_dla_modelu_domyslnego(self):
        self._ustaw_z_globalnym(
            model_domyslny={"recenzja": "sonnet", "kod": "neon-medium"},
            rownolegle=2,
        )
        teraz = datetime.now()
        do_iso = (teraz + timedelta(hours=2)).isoformat(timespec="seconds")

        # pula claude wyczerpana -> recenzja (domyslnie sonnet) przelacza sie na gemini-4-neon-high
        zapisz(
            self.korzen / "_logi" / "pule.json",
            json.dumps({
                "claude": {
                    "wyczerpana": teraz.isoformat(timespec="seconds"),
                    "rodzaj": "5h",
                    "reset": do_iso,
                    "do": do_iso,
                    "probka": "quota",
                    "pas": self.AGENT,
                    "rozmowa": "c1",
                }
            }),
        )
        self.paczka("ZAD-LIM-1", Typ="recenzja")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self.rozmowy[0]["model"], "gemini-4-neon-high")

        # obie pule wyczerpane -> status limit takze przy modelu domyslnym
        zapisz(
            self.korzen / "_logi" / "pule.json",
            json.dumps({
                "claude": {"rodzaj": "5h", "reset": do_iso, "do": do_iso},
                "gemini": {"rodzaj": "5h", "reset": do_iso, "do": do_iso},
            }),
        )
        self.paczka("ZAD-LIM-2", Typ="kod")
        self.assertEqual(self.relay(), 0)
        self.assertEqual(len(self.rozmowy), 1)
        self.assertEqual(self.done("ZAD-LIM-2")["status"], "limit")


class TestZlecBezDomyslnegoModelu(unittest.TestCase):
    """zlec.py bez --model nie zapisuje linii Model; z --model zapisuje ja jak dotad."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zlec_model_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.korzen = self.tmp / "korzen"
        self.agent = "agent_0027"
        (self.korzen / self.agent / "input").mkdir(parents=True)
        (self.korzen / self.agent / "output").mkdir(parents=True)
        (self.korzen / self.agent / "relay.puls").write_text("2026-11-28T10:00:00\n", encoding="utf-8")
        self.cfg_plik = self.tmp / "pasy.json"
        self.cfg_plik.write_text(
            json.dumps({"korzen": str(self.korzen), "pasy": {self.agent: {"bez_repo": True}}}),
            encoding="utf-8",
        )
        self.komunikaty = []
        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen),
            (czekaj, "PASY", self.cfg_plik),
            (zlec.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def test_zlec_bez_modelu_nie_pisze_linii_model(self):
        kod = zlec.main([self.agent, "ZAD-801", "--cel", "Bez modelu", "--bez-czekania"])
        self.assertEqual(kod, 0)
        tekst = (self.korzen / self.agent / "input" / "ZAD-801" / "PACZKA.md").read_text(encoding="utf-8")
        self.assertNotIn("**Model:**", tekst)
        self.assertIsNone(relay.pole(tekst, "Model"))
        self.assertTrue(any("domyslny wg typu" in k for k in self.komunikaty), self.komunikaty)

    def test_zlec_z_modelem_pisze_linie_model(self):
        kod = zlec.main([self.agent, "ZAD-802", "--cel", "Z modelem", "--model", "sonnet", "--bez-czekania"])
        self.assertEqual(kod, 0)
        tekst = (self.korzen / self.agent / "input" / "ZAD-802" / "PACZKA.md").read_text(encoding="utf-8")
        self.assertIn("- **Model:** sonnet", tekst)
        self.assertEqual(relay.pole(tekst, "Model"), "sonnet")


if __name__ == "__main__":
    unittest.main()
