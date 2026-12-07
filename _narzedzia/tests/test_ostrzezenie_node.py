"""Testy odbior_auto.py: ostrzezenie, gdy Node bramki rozni sie od .nvmrc repozytorium.

Tymczasowe repozytoria git jak w test_auto; wersja Node bramki z atrapy `wersja_node`, bez prawdziwego `node`.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import odbior_auto  # noqa: E402
import test_auto  # noqa: E402
import uzycie  # noqa: E402

NODE_BRAMKI = "v22.23.5"
ZMIANA = {"web/app.py": "def wartosc():\n    return 2\n"}


def nie_uruchamiaj_node(_env):
    raise AssertionError("wersja_node nie powinna byc wolana")


class TestOstrzezenieNodeBramka(test_auto.BazaAuto):
    def przygotuj(self, pliki_repo=None, polecenia=None):
        """Baza z plikami wersji Node (np. {'.nvmrc': '22.13\\n'}), paczka z patchem w web/app.py."""
        if pliki_repo:
            for nazwa, tresc in pliki_repo.items():
                test_auto.zapisz(self.zrodlo / nazwa, tresc)
            self.hash1 = test_auto.commit(self.zrodlo, "wersja node")
        if polecenia is not None:
            self.cfg["pasy"][self.AGENT]["bramka"]["polecenia"] = polecenia
            self.zapisz_cfg()
        self.dodaj_odebrane(3)
        id_ = test_auto.ID_BEZ_LOSU
        self.paczka_md(id_, dozwolone=("web/...",))
        folder = self.utworz_wynik(id_, patch=self.zrob_patch(ZMIANA))
        return id_, folder

    def uruchom(self, wersja=NODE_BRAMKI):
        atrapa = nie_uruchamiaj_node if wersja is None else (lambda _env: wersja)
        with mock.patch.object(odbior_auto, "wersja_node", side_effect=atrapa) as m:
            self.assertEqual(self.uruchom_auto(), 0)
        return m

    def linie_ostrzezenia(self, folder):
        return [l for l in (folder / "bramka.log").read_text(encoding="utf-8").splitlines()
                if "ostrzezenie_node" in l]

    def szkic(self, folder):
        return (folder / "ODBIOR_szkic.md").read_text(encoding="utf-8").splitlines()

    def test_nvmrc_inna_wersja_daje_ostrzezenie_bez_zmiany_statusu(self):
        id_, folder = self.przygotuj({".nvmrc": "22.13\n"})
        self.uruchom()
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["ostrzezenie_node"], {"bramka": "22.23.5", "repo": "22.13", "plik": ".nvmrc"})
        # status i poziom jak bez ostrzezenia (zielona, A, bez powodow, galaz)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["powod"], "ok")
        self.assertEqual(auto["poziom"], "A")
        self.assertEqual(auto["powody"], [])
        self.assertEqual(auto["galaz"], f"gemini-{id_}")
        tekst = (folder / "bramka.log").read_text(encoding="utf-8")
        self.assertTrue(tekst.startswith(f"=== srodowisko ===\nnode: {NODE_BRAMKI}\n"))
        self.assertEqual(self.linie_ostrzezenia(folder),
                         ["[WARN] ostrzezenie_node: Node bramki 22.23.5, repozytorium 22.13 (.nvmrc)"])
        self.assertEqual(self.szkic(folder), [
            "przyjeta:",
            "poziom: A",
            "bramka: zielona",
            f"galaz: gemini-{id_}",
            "ostrzezenie_node: Node bramki 22.23.5, repozytorium 22.13 (.nvmrc)",
            "min_odbioru:",
            "uwagi:",
        ])
        self.sprawdz_czysto(id_, folder)

    def test_czerwona_bramka_z_ostrzezeniem_zostaje_czerwona(self):
        id_, folder = self.przygotuj({".nvmrc": "22.13\n"},
                                     polecenia=[[sys.executable, "-c", "import sys; sys.exit(3)"]])
        self.uruchom()
        auto = self.wczytaj_auto(folder)
        self.assertEqual(auto["bramka"], "czerwona")
        self.assertEqual(auto["powod"], "polecenie_kod_3")
        self.assertEqual(auto["poziom"], "zwrot")
        self.assertEqual(auto["powody"], ["polecenie_kod_3"])
        self.assertEqual(auto["ostrzezenie_node"]["repo"], "22.13")
        self.assertEqual(len(self.linie_ostrzezenia(folder)), 1)
        self.sprawdz_czysto(id_, folder)

    def sprawdz_brak(self, pliki_repo, wersja=NODE_BRAMKI):
        id_, folder = self.przygotuj(pliki_repo)
        self.uruchom(wersja)
        auto = self.wczytaj_auto(folder)
        self.assertNotIn("ostrzezenie_node", auto)
        self.assertEqual(auto["bramka"], "zielona")
        self.assertEqual(auto["poziom"], "A")
        self.assertEqual(self.linie_ostrzezenia(folder), [])
        self.assertEqual(len(self.szkic(folder)), 6)
        self.sprawdz_czysto(id_, folder)

    def test_nvmrc_ta_sama_wersja_z_v_i_poprawka_bez_ostrzezenia(self):
        self.sprawdz_brak({".nvmrc": "v22.23.1\n"})

    def test_nvmrc_sam_major_zgodny_bez_ostrzezenia(self):
        self.sprawdz_brak({".nvmrc": "22\n"})

    def test_nvmrc_alias_lts_bez_ostrzezenia_i_bez_node(self):
        # przy aliasie nie ma czego porownac: atrapa sprawdza, ze bramka nie pyta node drugi raz
        id_, folder = self.przygotuj({".nvmrc": "lts/*\n"})
        wywolania = []

        def atrapa(_env):
            wywolania.append(1)
            return NODE_BRAMKI

        with mock.patch.object(odbior_auto, "wersja_node", side_effect=atrapa):
            self.assertEqual(self.uruchom_auto(), 0)
        self.assertNotIn("ostrzezenie_node", self.wczytaj_auto(folder))
        self.assertEqual(len(wywolania), 1)       # tylko naglowek bramka.log
        self.assertEqual(self.linie_ostrzezenia(folder), [])
        self.sprawdz_czysto(id_, folder)

    def test_brak_pliku_bez_ostrzezenia(self):
        self.sprawdz_brak(None)

    def test_node_version_jest_sprawdzany_gdy_brak_nvmrc(self):
        id_, folder = self.przygotuj({".node-version": "20.11.0\n"})
        self.uruchom()
        self.assertEqual(self.wczytaj_auto(folder)["ostrzezenie_node"],
                         {"bramka": "22.23.5", "repo": "20.11.0", "plik": ".node-version"})

    def test_brak_node_w_path_bez_ostrzezenia(self):
        self.sprawdz_brak({".nvmrc": "22.13\n"}, wersja="brak w PATH")


class TestFunkcjeWersjiNode(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nvmrc_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def repo(self, tresc, nazwa=".nvmrc"):
        (self.tmp / nazwa).write_text(tresc, encoding="utf-8")
        return odbior_auto.wersja_node_repo(self.tmp)

    def test_odczyt_pliku(self):
        self.assertIsNone(odbior_auto.wersja_node_repo(self.tmp))
        self.assertEqual(self.repo("v22.23.1\n"), (".nvmrc", "22.23.1"))
        self.assertEqual(self.repo("\n  22.13  # komentarz\n"), (".nvmrc", "22.13"))
        for alias in ("lts/*", "node", "lts/iron", "", "stable"):
            self.assertIsNone(self.repo(alias + "\n"), alias)

    def test_nvmrc_ma_pierwszenstwo_przed_node_version(self):
        self.repo("20.1\n", ".node-version")
        self.assertEqual(odbior_auto.wersja_node_repo(self.tmp), (".node-version", "20.1"))
        self.assertEqual(self.repo("22.13\n"), (".nvmrc", "22.13"))

    def test_porownanie(self):
        p = odbior_auto.porownaj_node
        self.assertIs(p("v22.23.5", "22.23"), True)
        self.assertIs(p("v22.23.5", "22.23.1"), True)
        self.assertIs(p("v22.23.5", "22"), True)
        self.assertIs(p("v22.23.5", "22.13"), False)
        self.assertIs(p("v22.23.5", "20"), False)
        self.assertIs(p("v23.1.0", "22.23"), False)
        self.assertIsNone(p("brak w PATH", "22.13"))
        self.assertIsNone(p("blad: OSError", "22"))

    def test_ostrzezenie_bez_pliku_nie_pyta_node(self):
        with mock.patch.object(odbior_auto, "wersja_node", side_effect=nie_uruchamiaj_node):
            self.assertIsNone(odbior_auto.ostrzezenie_node(self.tmp, {}))
            self.repo("lts/*\n")
            self.assertIsNone(odbior_auto.ostrzezenie_node(self.tmp, {}))
        self.repo("22.13\n")
        with mock.patch.object(odbior_auto, "wersja_node", return_value=NODE_BRAMKI):
            self.assertEqual(odbior_auto.ostrzezenie_node(self.tmp, {}),
                             {"bramka": "22.23.5", "repo": "22.13", "plik": ".nvmrc"})


class TestUzycieOstrzezenieNode(unittest.TestCase):
    def test_uzycie_liczy_bramki_z_ostrzezeniem_node(self):
        tmp = Path(tempfile.mkdtemp(prefix="uzycie_node_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        ostrz = {"bramka": "22.23.5", "repo": "22.13", "plik": ".nvmrc"}
        for pas, nazwa, auto in (("agent_0006", "ZAD-1_x", {"bramka": "zielona", "ostrzezenie_node": ostrz}),
                                 ("agent_0006", "ZAD-2_x", {"bramka": "zielona"}),
                                 ("agent_0007", "ZAD-3_x", {"bramka": "czerwona", "ostrzezenie_node": ostrz}),
                                 ("agent_0007", "ZAD-4_x", None)):
            d = tmp / pas / "output" / nazwa
            d.mkdir(parents=True)
            if auto is not None:
                (d / "AUTO.json").write_text(json.dumps(auto), encoding="utf-8")
        self.assertEqual(uzycie.bramki_z_ostrzezeniem_node(sorted((tmp / "agent_0006" / "output").iterdir())), 1)
        self.assertIn("Bramki z ostrzeżeniem: Node bramki inny niż `.nvmrc` repozytorium: 2", uzycie.podsumuj(tmp))


if __name__ == "__main__":
    unittest.main()
