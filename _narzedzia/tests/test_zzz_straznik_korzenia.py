"""Straznik korzenia kolejki: zaden test nie czyta ani nie zapisuje stanu w prawdziwym korzeniu.

unittest discover importuje wszystkie moduly testow, zanim uruchomi pierwszy test. Przy imporcie tego modulu
stale KORZEN modulow kolejki (domyslnie prawdziwy korzen z ustawienia.py) dostaja
pusty katalog-atrape. Test, ktory nie podmieni korzenia na swoj katalog tymczasowy, czyta wtedy pusta atrape
(a nie prawdziwe _logi/ostatni_start.json, okna_pul.json, pule.json) i zostawia w niej pliki; test straznika
(plik "zzz", uruchamiany jako ostatni) wypisuje je jako blad.

Porownanie czasow modyfikacji prawdziwego <korzen>/_logi przed i po biegu nie nadaje sie na straznika:
w produkcji dzialajacy relay odswieza te pliki co minute, wiec wynik zalezalby od harmonogramu, nie od testow.
Przy biegu pojedynczego pliku (-p "test_pas*.py") straznik nie jest importowany; testy i tak podmieniaja korzen.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import czekaj  # noqa: E402
import panel  # noqa: E402
import pauza  # noqa: E402
import probnik_appinfo  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import uzycie  # noqa: E402
import wiadra  # noqa: E402

MODULY_Z_KORZENIEM = (relay, czekaj, pauza, uzycie, probnik_appinfo, panel)
PRAWDZIWE_KORZENIE = sorted({str(m.KORZEN) for m in MODULY_Z_KORZENIEM} | {str(KOD.parent)})
ATRAPA = Path(tempfile.mkdtemp(prefix="atrapa_korzenia_"))
for _modul in MODULY_Z_KORZENIEM:
    _modul.KORZEN = ATRAPA
# bezpiecznik termiczny: zaden test nie uruchamia prawdziwego PowerShell; odczyt "chlodny" atrapy
PRAWDZIWY_CZYTNIK = wiadra.CZYTNIK_TEMPERATURY
wiadra.CZYTNIK_TEMPERATURY = lambda: {"temp_c": 50.0, "dlawienie": False, "cpu_proc": 5, "strefa": "atrapa"}


def pliki_w(katalog):
    return sorted(os.path.relpath(os.path.join(rodzic, n), katalog)
                  for rodzic, _, pliki in os.walk(katalog) for n in pliki)


def tearDownModule():
    shutil.rmtree(ATRAPA, ignore_errors=True)


class TestStraznikKorzenia(unittest.TestCase):
    def test_zaden_test_nie_uzyl_domyslnego_korzenia(self):
        self.assertEqual(pliki_w(ATRAPA), [], f"testy pisaly do domyslnego korzenia kolejki zamiast do katalogu "
                                             f"tymczasowego (w produkcji: {', '.join(PRAWDZIWE_KORZENIE)})")

    def test_podmiany_korzenia_przywrocone(self):
        for modul in MODULY_Z_KORZENIEM:
            self.assertEqual(Path(modul.KORZEN), ATRAPA, f"{modul.__name__}.KORZEN nie przywrocony po tescie")

    def test_czytnik_temperatury_podmieniony(self):
        self.assertIsNot(wiadra.CZYTNIK_TEMPERATURY, PRAWDZIWY_CZYTNIK, "test przywrocil prawdziwy odczyt temperatury")

    def test_atrapa_poza_prawdziwymi_korzeniami(self):
        for korzen in PRAWDZIWE_KORZENIE:
            self.assertFalse(ATRAPA.resolve().is_relative_to(Path(korzen).resolve()), korzen)


if __name__ == "__main__":
    unittest.main()
