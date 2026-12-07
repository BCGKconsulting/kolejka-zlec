"""Testy dodatkowych wzorcow plikow zakazanych z konfiguracji pasa.

Wszystko na tymczasowych repozytoriach git (atrapy jak w test_auto.py i test_bramka_powtorz.py), bez sieci.
"""
import json
import sys
import unittest
from pathlib import Path

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import odbior_auto  # noqa: E402
import test_auto  # noqa: E402
import test_bramka_powtorz  # noqa: E402

SKRYPT_STOP = "scripts/stop-app.ps1"
SKRYPT_PODKAT = "scripts/sub/x.ps1"


class TestJestZakazanyWzorce(unittest.TestCase):
    def test_skrypt_aplikacji_zakazany_z_wzorcem_i_dozwolony_bez(self):
        self.assertTrue(odbior_auto.jest_zakazany(SKRYPT_STOP, ["scripts/*"]))
        self.assertFalse(odbior_auto.jest_zakazany(SKRYPT_STOP))
        self.assertFalse(odbior_auto.jest_zakazany(SKRYPT_STOP, []))
        self.assertFalse(odbior_auto.jest_zakazany(SKRYPT_STOP, None))

    def test_podkatalog_i_ukosniki_windows(self):
        for sciezka in (
            SKRYPT_PODKAT,
            r"scripts\stop-app.ps1",
            r"scripts\sub\x.ps1",
            "scripts/restart-resident-jobs.ps1",
            "scripts/promote-jobs.ps1",
            "scripts/update-jobs-worktree.ps1",
        ):
            self.assertTrue(odbior_auto.jest_zakazany(sciezka, ["scripts/*"]), sciezka)
            self.assertTrue(odbior_auto.jest_zakazany(sciezka, [r"scripts\*"]), sciezka)

    def test_inne_sciezki_niezakazane(self):
        for sciezka in ("web/src/a.ts", "jobs/mail/x.py", "web/scripts/stop-app.ps1"):
            self.assertFalse(odbior_auto.jest_zakazany(sciezka, ["scripts/*"]), sciezka)

    def test_stale_reguly_dzialaja_dalej_z_wzorcami(self):
        for sciezka in ("package.json", ".env.local", "jobs/_shared/test_deploy_x.py", "app.config.json"):
            self.assertTrue(odbior_auto.jest_zakazany(sciezka, ["scripts/*"]), sciezka)

    def test_zly_typ_wzorcow_nie_blokuje_zwyklych_plikow(self):
        for zly in ("scripts/*", 123, {"a": "scripts/*"}):
            self.assertFalse(odbior_auto.jest_zakazany("web/src/a.ts", zly), repr(zly))
            self.assertFalse(odbior_auto.jest_zakazany(SKRYPT_STOP, zly), repr(zly))


class TestBramkaZakazaneWzorce(test_bramka_powtorz.BazaBramki):
    def setUp(self):
        super().setUp()
        self.zwykla = self.licznik_cmd("zwykla", [0])

    def ustaw_wzorce(self, wzorce):
        pas = self.cfg["pasy"][self.AGENT]
        if wzorce is None:
            pas.pop("zakazane_wzorce", None)
        else:
            pas["zakazane_wzorce"] = wzorce
        self.zapisz_cfg()

    def zak_cmd(self, kody=(0,), gdy_tylko=("scripts/*", "jobs/_shared/*")):
        cmd = self.licznik_cmd(
            "zakazane", kody,
            extra=f"import os\nprint('STOP_JEST', os.path.isfile({SKRYPT_STOP!r}))\n",
        )
        return {"gdy_tylko": list(gdy_tylko), "polecenia": [{"polecenie": cmd, "katalog": "."}]}

    def test_analizuj_patch_ze_wzorcami_i_bez(self):
        patch_txt = self.zrob_patch({
            SKRYPT_STOP: "Stop-Process\n",
            SKRYPT_PODKAT: "Write-Host 1\n",
            "web/src/a.ts": "export const a = 1;\n",
            "jobs/mail/x.py": "X = 1\n",
        })
        plik = self.tmp / "zmiany.patch"
        plik.write_text(patch_txt, encoding="utf-8")

        bez = odbior_auto.analizuj_patch(plik, "", cwd=self.zrodlo)
        self.assertEqual(bez["zakazane"], [])

        ze = odbior_auto.analizuj_patch(plik, "", cwd=self.zrodlo, zakazane_wzorce=["scripts/*"])
        self.assertEqual(ze["zakazane"], [SKRYPT_STOP, SKRYPT_PODKAT])

    def test_pas_z_przy_zakazanych_jak_agent_0006(self):
        self.ustaw_wzorce(["scripts/*"])
        self.ustaw_bramke([self.zwykla], przy_zakazanych=self.zak_cmd((0,)))
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT_STOP: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)

        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "wstrzymana")
        self.assertEqual(a["powod"], "pliki_zakazane_testy_zielone")
        self.assertEqual(a["testy_przy_zakazanych"], "zielone")
        self.assertEqual(a["poziom"], "C")
        self.assertEqual(a["powody"], [f"pliki_zakazane:{SKRYPT_STOP}"])
        self.assertEqual(a["patch"]["zakazane"], [SKRYPT_STOP])
        self.assertIsNone(a["galaz"])
        self.assertEqual(self.przebiegi("zakazane"), 1)
        self.assertEqual(self.przebiegi("zwykla"), 0)
        self.assertIn("STOP_JEST True", (folder / "bramka.log").read_text(encoding="utf-8"))
        self.assertEqual(test_auto.git("branch", "--list", "gemini-*", cwd=self.zrodlo), "")

    def test_pas_bez_przy_zakazanych_jak_agent_0015(self):
        self.ustaw_wzorce(["scripts/*"])
        self.ustaw_bramke([self.zwykla])
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT_STOP: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)

        a = self.wczytaj_auto(folder)
        self.assertEqual((a["bramka"], a["powod"], a["poziom"]), ("wstrzymana", "pliki_zakazane", "C"))
        self.assertEqual(a["patch"]["zakazane"], [SKRYPT_STOP])
        self.assertEqual(a["polecenia"], [])
        self.assertNotIn("testy_przy_zakazanych", a)
        self.assertIsNone(a["galaz"])
        self.assertEqual(self.przebiegi("zwykla"), 0)

    def test_pas_bez_klucza_zakazane_wzorce_puszcza_skrypt_zwykla_bramka(self):
        self.ustaw_wzorce(None)
        self.ustaw_bramke([self.zwykla])
        folder = self.utworz_wynik(self.id_, patch=self.zrob_patch({SKRYPT_STOP: "Write-Host 1\n"}))
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)

        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "zielona")
        self.assertEqual(a["patch"]["zakazane"], [])
        self.assertEqual(self.przebiegi("zwykla"), 1)

    def test_zwykle_pliki_przechodza_przy_zakazane_wzorce(self):
        self.ustaw_wzorce(["scripts/*"])
        self.ustaw_bramke([self.zwykla])
        patch = self.zrob_patch({"web/src/a.ts": "export const a = 1;\n", "jobs/mail/x.py": "X = 1\n"})
        folder = self.utworz_wynik(self.id_, patch=patch)
        self.assertEqual(self.uruchom_auto(), 0)
        self.sprawdz_czysto(self.id_, folder)

        a = self.wczytaj_auto(folder)
        self.assertEqual(a["bramka"], "zielona")
        self.assertEqual(a["patch"]["zakazane"], [])
        self.assertEqual(self.przebiegi("zwykla"), 1)

    def test_pasy_example_ma_zakazane_wzorce(self):
        przyklad = json.loads((KOD / "pasy.example.json").read_text(encoding="utf-8-sig"))
        pas = przyklad["pasy"]["agent_0001"]
        self.assertEqual(pas.get("zakazane_wzorce"), ["scripts/*"])
        pz = odbior_auto.konfiguracja_przy_zakazanych(pas["bramka"])
        self.assertIsNotNone(pz)
        self.assertTrue(odbior_auto.wszystkie_pasuja([SKRYPT_STOP, SKRYPT_PODKAT], pz["gdy_tylko"]))
        self.assertIn("test_scripts_*.py", pz["polecenia"][0]["polecenie"])
        self.assertIsNone(odbior_auto.konfiguracja_przy_zakazanych(przyklad["pasy"]["agent_0002"].get("bramka") or {}))


if __name__ == "__main__":
    unittest.main()
