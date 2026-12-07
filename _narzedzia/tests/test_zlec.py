"""Testy jednostkowe zlec.py. Wszystko w katalogach tymczasowych, bez dotykania kolejki."""
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import czekaj  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import zlec  # noqa: E402


class TestZlec(unittest.TestCase):
    AGENT_REPO = "agent_0015"
    AGENT_DOK = "agent_0027"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zlec_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.korzen = self.tmp / "korzen"
        for agent in (self.AGENT_REPO, self.AGENT_DOK):
            (self.korzen / agent / "input").mkdir(parents=True)
            (self.korzen / agent / "output").mkdir(parents=True)
            (self.korzen / agent / "relay.puls").write_text("2026-11-27T10:00:00\n", encoding="utf-8")
        self.cfg = {
            "korzen": str(self.korzen),
            "pasy": {
                self.AGENT_REPO: {"zrodlo": str(self.tmp / "fake_repo"), "galaz": "main"},
                self.AGENT_DOK: {"bez_repo": True},
            },
        }
        self.cfg_plik = self.tmp / "pasy.json"
        self.cfg_plik.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.tlo = []
        self.komunikaty = []
        for cel, nazwa, wartosc in (
            (czekaj, "KORZEN", self.korzen),
            (czekaj, "PASY", self.cfg_plik),
            (czekaj, "CO_ILE_S", 0),
            (czekaj.eksport, "uruchom_w_tle", self.tlo.append),
            (zlec.eksport, "wypisz", self.komunikaty.append),
        ):
            p = mock.patch.object(cel, nazwa, wartosc)
            p.start()
            self.addCleanup(p.stop)

    def uruchom(self, *args):
        self.komunikaty.clear()
        return zlec.main(list(args))

    def paczka_dir(self, agent, id_):
        return self.korzen / agent / "input" / id_

    def tekst_paczki(self, agent, id_):
        return (self.paczka_dir(agent, id_) / "PACZKA.md").read_text(encoding="utf-8")

    def test_zlozona_paczka_z_sekcjami_i_gotowa(self):
        pol = self.tmp / "zadanie.md"
        pol.write_text("Szczegolowy opis zadania.\nKrok 2.", encoding="utf-8-sig")
        mat = self.tmp / "notatka.txt"
        mat.write_text("dane wejsciowe", encoding="utf-8")

        kod = self.uruchom(
            self.AGENT_DOK, "ZAD-101",
            "--cel", "Przygotowac analize",
            "--polecenie", str(pol),
            "--material", str(mat),
            "--kryterium", "Pierwsze kryterium.",
            "--kryterium", "Drugie kryterium.",
            "--model", "sonnet",
            "--bez-czekania",
        )
        self.assertEqual(kod, 0)
        folder = self.paczka_dir(self.AGENT_DOK, "ZAD-101")
        self.assertTrue((folder / "GOTOWA").is_file())
        tekst = self.tekst_paczki(self.AGENT_DOK, "ZAD-101")
        for oczekiwane in (
            "# Paczka ZAD-101",
            f"- **Folder agenta:** {self.AGENT_DOK}",
            f"- **Zleca:** {self.AGENT_DOK}",
            f"- **Data:** {date.today().isoformat()}",
            "- **Model:** sonnet",
            "- **Typ:** dokument",
            "## Cel\nPrzygotowac analize",
            "## Zadanie\nSzczegolowy opis zadania.\nKrok 2.",
            "## Materiały\nPliki do pracy są w `materialy\\` tej paczki:\n- `materialy\\notatka.txt`",
            "## Kryteria odbioru\n1. Pierwsze kryterium.\n2. Drugie kryterium.",
            "## Czego nie robić",
        ):
            self.assertIn(oczekiwane, tekst)

    def test_samo_polecenie_bez_celu(self):
        pol = self.tmp / "pol.md"
        pol.write_text("Tresc tylko w pliku.", encoding="utf-8")
        kod = self.uruchom(self.AGENT_DOK, "ZAD-102", "--polecenie", str(pol), "--bez-czekania")
        self.assertEqual(kod, 0)
        tekst = self.tekst_paczki(self.AGENT_DOK, "ZAD-102")
        self.assertIn("## Cel\nOpis zadania jest w sekcji „Zadanie” poniżej.", tekst)
        self.assertIn("## Zadanie\nTresc tylko w pliku.", tekst)

    def test_materialy_plik_i_folder(self):
        plik = self.tmp / "raport.csv"
        plik.write_text("a,b\n1,2\n", encoding="utf-8")
        kat = self.tmp / "zestaw"
        (kat / "pod").mkdir(parents=True)
        (kat / "info.txt").write_text("glowny", encoding="utf-8")
        (kat / "pod" / "wiersz.txt").write_text("zagniezdzony", encoding="utf-8")

        kod = self.uruchom(
            self.AGENT_DOK, "ZAD-103",
            "--cel", "Przetworz materialy",
            "--material", str(plik),
            "--material", str(kat),
            "--bez-czekania",
        )
        self.assertEqual(kod, 0)
        mat_dir = self.paczka_dir(self.AGENT_DOK, "ZAD-103") / "materialy"
        self.assertEqual((mat_dir / "raport.csv").read_text(encoding="utf-8"), "a,b\n1,2\n")
        self.assertEqual((mat_dir / "zestaw" / "info.txt").read_text(encoding="utf-8"), "glowny")
        self.assertEqual((mat_dir / "zestaw" / "pod" / "wiersz.txt").read_text(encoding="utf-8"), "zagniezdzony")
        tekst = self.tekst_paczki(self.AGENT_DOK, "ZAD-103")
        self.assertIn("- `materialy\\raport.csv`", tekst)
        self.assertIn("- `materialy\\zestaw`", tekst)

    def test_domyslny_typ_pas_z_repo_i_bez_repo(self):
        self.assertEqual(self.uruchom(self.AGENT_REPO, "ZAD-201", "--cel", "Zmiana kodu", "--bez-czekania"), 0)
        tekst_repo = self.tekst_paczki(self.AGENT_REPO, "ZAD-201")
        self.assertIn("- **Typ:** kod", tekst_repo)
        self.assertNotIn("Pliki wynikowe są w `pliki\\` folderu wyniku.", tekst_repo)
        self.assertNotIn("Sieć", tekst_repo)

        self.assertEqual(self.uruchom(self.AGENT_DOK, "ZAD-202", "--cel", "Analiza", "--bez-czekania"), 0)
        tekst_dok = self.tekst_paczki(self.AGENT_DOK, "ZAD-202")
        self.assertIn("- **Typ:** dokument", tekst_dok)
        self.assertIn("Pliki wynikowe są w `pliki\\` folderu wyniku.", tekst_dok)
        self.assertNotIn("Sieć", tekst_dok)

    def test_siec_naglowek_typ_dokument_i_kryteria(self):
        # w pasie z repozytorium --siec ustawia Typ dokument
        kod = self.uruchom(self.AGENT_REPO, "ZAD-301", "--cel", "Research w sieci", "--siec", "--bez-czekania")
        self.assertEqual(kod, 0)
        tekst = self.tekst_paczki(self.AGENT_REPO, "ZAD-301")
        self.assertIn("- **Typ:** dokument", tekst)
        self.assertIn("- **Sieć:** tak", tekst)
        self.assertIn("Pliki wynikowe są w `pliki\\` folderu wyniku.", tekst)
        self.assertIn("Każdy fakt z sieci ma w raporcie źródło: adres strony i datę dostępu.", tekst)

        # bez --siec nie ma pola Siec ani kryterium o zrodlach
        kod2 = self.uruchom(self.AGENT_REPO, "ZAD-302", "--cel", "Notatka", "--typ", "dokument", "--bez-czekania")
        self.assertEqual(kod2, 0)
        tekst2 = self.tekst_paczki(self.AGENT_REPO, "ZAD-302")
        self.assertNotIn("**Sieć:**", tekst2)
        self.assertIn("Pliki wynikowe są w `pliki\\` folderu wyniku.", tekst2)
        self.assertNotIn("Każdy fakt z sieci ma w raporcie źródło", tekst2)

        # --siec z --typ recenzja w pasie bez repozytorium jest dozwolone
        kod3 = self.uruchom(
            self.AGENT_DOK, "ZAD-303", "--cel", "Recenzja ze zrodlami", "--typ", "recenzja", "--siec", "--bez-czekania"
        )
        self.assertEqual(kod3, 0)
        tekst3 = self.tekst_paczki(self.AGENT_DOK, "ZAD-303")
        self.assertIn("- **Typ:** recenzja", tekst3)
        self.assertIn("- **Sieć:** tak", tekst3)
        self.assertNotIn("Pliki wynikowe są w `pliki\\` folderu wyniku.", tekst3)
        self.assertIn("Każdy fakt z sieci ma w raporcie źródło: adres strony i datę dostępu.", tekst3)

    def test_bledy_wywolania_siec_baza_cel_material_agent_id(self):
        przypadki = [
            # --siec z --typ kod
            (self.AGENT_REPO, "ZAD-401", ["--cel", "x", "--siec", "--typ", "kod"]),
            (self.AGENT_DOK, "ZAD-402", ["--cel", "x", "--siec", "--typ", "kod"]),
            # --siec z --typ recenzja w pasie z repozytorium
            (self.AGENT_REPO, "ZAD-403", ["--cel", "x", "--siec", "--typ", "recenzja"]),
            # --baza i --porownaj z Typem dokument (jawny, domyslny bez repo, domyslny przez --siec)
            (self.AGENT_REPO, "ZAD-404", ["--cel", "x", "--typ", "dokument", "--baza", "abc1234"]),
            (self.AGENT_DOK, "ZAD-405", ["--cel", "x", "--baza", "abc1234"]),
            (self.AGENT_REPO, "ZAD-406", ["--cel", "x", "--siec", "--baza", "abc1234"]),
            (self.AGENT_DOK, "ZAD-407", ["--cel", "x", "--porownaj", "abc1234"]),
            # brak --cel i --polecenie
            (self.AGENT_DOK, "ZAD-408", []),
            # nieistniejacy material
            (self.AGENT_DOK, "ZAD-409", ["--cel", "x", "--material", str(self.tmp / "nie_ma.txt")]),
            # agent bez pasa w pasy.json
            ("agent_0099", "ZAD-410", ["--cel", "x"]),
        ]
        for agent, id_, opcje in przypadki:
            with self.subTest(agent=agent, id=id_, opcje=opcje):
                kod = self.uruchom(agent, id_, *opcje, "--bez-czekania")
                self.assertEqual(kod, 2)
                self.assertTrue(any(k.startswith("NIE ZLECONO:") for k in self.komunikaty), self.komunikaty)
                self.assertFalse(self.paczka_dir(agent, id_).exists())

    def test_bledy_zle_id_i_agent(self):
        for zle_id in ("ZAD_1", "ZAD 1", "../ZAD-1", ".ZAD"):
            with self.subTest(id=zle_id):
                self.assertEqual(self.uruchom(self.AGENT_DOK, zle_id, "--cel", "x", "--bez-czekania"), 2)
                self.assertFalse((self.korzen / self.AGENT_DOK / "input" / zle_id).exists())
        # ID zaczynajace sie od myslnika (przekazane po "--", zeby ominac parser opcji)
        self.assertEqual(self.uruchom("--cel", "x", "--bez-czekania", "--", self.AGENT_DOK, "-ZAD"), 2)
        self.assertFalse((self.korzen / self.AGENT_DOK / "input" / "-ZAD").exists())
        self.assertEqual(self.uruchom("zly_agent", "ZAD-411", "--cel", "x", "--bez-czekania"), 2)

    def test_blad_istniejace_id_input_archiwum_output(self):
        # 1) juz istnieje w input\
        istn = self.paczka_dir(self.AGENT_DOK, "ZAD-501")
        istn.mkdir()
        self.assertEqual(self.uruchom(self.AGENT_DOK, "ZAD-501", "--cel", "x", "--bez-czekania"), 2)
        self.assertFalse((istn / "GOTOWA").exists())
        self.assertFalse((istn / "PACZKA.md").exists())

        # 2) istnieje w input\_archiwum\
        (self.korzen / self.AGENT_DOK / "input" / "_archiwum" / "ZAD-502").mkdir(parents=True)
        self.assertEqual(self.uruchom(self.AGENT_DOK, "ZAD-502", "--cel", "x", "--bez-czekania"), 2)
        self.assertFalse(self.paczka_dir(self.AGENT_DOK, "ZAD-502").exists())

        # 3) ma wynik w output\
        (self.korzen / self.AGENT_DOK / "output" / "ZAD-503_2026-11-27").mkdir(parents=True)
        self.assertEqual(self.uruchom(self.AGENT_DOK, "ZAD-503", "--cel", "x", "--bez-czekania"), 2)
        self.assertFalse(self.paczka_dir(self.AGENT_DOK, "ZAD-503").exists())

    def test_bez_czekania_i_wywolanie_czekaj(self):
        with mock.patch.object(zlec.czekaj, "czekaj", return_value=3) as atrapa:
            kod = self.uruchom(self.AGENT_DOK, "ZAD-601", "--cel", "Bez czekania", "--bez-czekania")
            self.assertEqual(kod, 0)
            atrapa.assert_not_called()

        with mock.patch.object(zlec.czekaj, "czekaj", return_value=0) as atrapa:
            kod = self.uruchom(self.AGENT_DOK, "ZAD-602", "--cel", "Czekaj ok", "--timeout-min", "15")
            self.assertEqual(kod, 0)
            atrapa.assert_called_once_with(self.AGENT_DOK, "ZAD-602", 15.0, nastepny="api")

        with mock.patch.object(zlec.czekaj, "czekaj", return_value=3) as atrapa:
            kod = self.uruchom(self.AGENT_DOK, "ZAD-603", "--cel", "Czekaj timeout")
            self.assertEqual(kod, 3)
            atrapa.assert_called_once_with(self.AGENT_DOK, "ZAD-603", 240, nastepny="api")

    def test_naglowek_czytany_przez_relay_pole(self):
        self.assertEqual(
            self.uruchom(
                self.AGENT_REPO, "ZAD-701",
                "--cel", "Research",
                "--model", "neon-xhigh",
                "--siec",
                "--bez-czekania",
            ),
            0,
        )
        tekst_siec = self.tekst_paczki(self.AGENT_REPO, "ZAD-701")
        self.assertEqual(relay.pole(tekst_siec, "Typ"), "dokument")
        self.assertEqual(relay.pole(tekst_siec, "Model"), "neon-xhigh")
        self.assertEqual(relay.pole(tekst_siec, "Sieć"), "tak")
        self.assertEqual(relay.pole(tekst_siec, "Sie[cć]"), "tak")

        self.assertEqual(
            self.uruchom(
                self.AGENT_REPO, "ZAD-702",
                "--cel", "Kod z baza",
                "--model", "opus-high",
                "--baza", "deadbeef",
                "--porownaj", "cafebabe",
                "--bez-czekania",
            ),
            0,
        )
        tekst_kod = self.tekst_paczki(self.AGENT_REPO, "ZAD-702")
        self.assertEqual(relay.pole(tekst_kod, "Typ"), "kod")
        self.assertEqual(relay.pole(tekst_kod, "Model"), "opus-high")
        self.assertEqual(relay.pole(tekst_kod, "Baza"), "deadbeef")
        self.assertEqual(relay.pole(tekst_kod, "Por[oó]wnaj"), "cafebabe")
        self.assertIsNone(relay.pole(tekst_kod, "Sieć"))
        self.assertIsNone(relay.pole(tekst_kod, "Sie[cć]"))


if __name__ == "__main__":
    unittest.main()
