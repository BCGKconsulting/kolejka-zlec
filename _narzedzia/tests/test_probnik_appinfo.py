"""Testy probnik_appinfo.py: bufor procesow, wykrycie zdarzenia i zrzut na atrapach, plik PID i --stop."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import probnik_appinfo as pr  # noqa: E402

BAZA = datetime(2026, 12, 1, 21, 46, 0).timestamp()         # pelna sekunda, zeby linie logu miały ten sam czas


class Atrapy:
    """Podmienione zrodla danych: lista procesow, PID uslugi, wiersze polecen i zegar."""

    def __init__(self):
        self.t = BAZA
        self.procesy = {4: (0, "System"), 100: (4, "svchost.exe")}
        self.usluga = 500
        self.wiersze = {}
        self.cim_wynik = {}
        self.cim_wywolania = []

    def zegar(self):
        return self.t

    def lista(self):
        return dict(self.procesy)

    def pid_uslugi(self):
        return self.usluga

    def wiersz(self, pid):
        return self.wiersze.get(pid)

    def cim(self, pidy):
        self.cim_wywolania.append(list(pidy))
        return {p: self.cim_wynik[p] for p in pidy if p in self.cim_wynik}


class BazaProbnika(unittest.TestCase):
    def setUp(self):
        self.korzen = Path(tempfile.mkdtemp(prefix="probnik_"))
        self.addCleanup(shutil.rmtree, self.korzen, ignore_errors=True)
        (self.korzen / "_logi").mkdir()
        self.a = Atrapy()
        self.p = pr.Probnik(self.korzen, lista=self.a.lista, pid_usl=self.a.pid_uslugi, wiersz=self.a.wiersz,
                            cim=None, zegar=self.a.zegar, wlasny_pid=999)

    def krok(self, dt=1.0):
        self.a.t += dt
        self.p.krok()

    def zrzuty(self):
        return sorted((self.korzen / "_logi").glob("appinfo_*.json"))


class TestBufor(BazaProbnika):
    def test_pierwsza_migawka_to_tylko_stan_wyjsciowy(self):
        self.p.krok()
        self.assertEqual(list(self.p.bufor), [])

    def test_nowy_proces_trafia_do_bufora_z_rodzicem_i_ucietym_wierszem(self):
        self.p.krok()
        self.a.procesy[200] = (100, "cmd.exe")
        self.a.wiersze[200] = "cmd.exe /c " + "x" * 400
        self.krok()
        self.assertEqual(len(self.p.bufor), 1)
        e = self.p.bufor[0]
        self.assertEqual((e["pid"], e["ppid"], e["nazwa"], e["rodzic_nazwa"]), (200, 100, "cmd.exe", "svchost.exe"))
        self.assertEqual(len(e["wiersz"]), pr.WIERSZ_MAX)
        self.assertTrue(e["wiersz"].startswith("cmd.exe /c x"))
        self.assertEqual(e["wiersz_zrodlo"], "peb")
        self.assertEqual(e["czas"], datetime.fromtimestamp(BAZA + 1).isoformat(timespec="milliseconds"))
        self.krok()                                                 # ten sam proces drugi raz nie jest nowy
        self.assertEqual(len(self.p.bufor), 1)

    def test_nazwa_rodzica_takze_po_jego_zakonczeniu(self):
        self.p.krok()
        self.a.procesy[200] = (100, "a.exe")
        self.krok()
        del self.a.procesy[100]
        self.a.procesy[300] = (100, "b.exe")                        # rodzic juz nie istnieje, nazwa z pamieci
        self.krok()
        self.assertEqual(self.p.bufor[-1]["rodzic_nazwa"], "svchost.exe")

    def test_brak_wiersza_polecen_jest_oznaczony(self):
        self.p.krok()
        self.a.procesy[200] = (100, "x.exe")
        self.krok()
        self.assertEqual((self.p.bufor[0]["wiersz"], self.p.bufor[0]["wiersz_zrodlo"]), ("", "brak"))

    def test_potomkowie_samego_probnika_sa_pomijani(self):
        self.p.krok()
        self.a.procesy[300] = (999, "powershell.exe")               # 999 = wlasny PID probnika
        self.a.procesy[301] = (300, "conhost.exe")
        self.a.procesy[302] = (100, "obcy.exe")
        self.krok()
        self.assertEqual([e["pid"] for e in self.p.bufor], [302])

    def test_bufor_trzyma_tylko_ostatnie_sekundy(self):
        self.p.krok()
        self.a.procesy[200] = (100, "stary.exe")
        self.krok()
        self.a.t += pr.BUFOR_S + pr.OPOZNIENIE_S - 1
        self.a.procesy[201] = (100, "nowy.exe")
        self.p.krok()
        self.assertEqual([e["pid"] for e in self.p.bufor], [200, 201])
        self.krok(2.0)
        self.assertEqual([e["pid"] for e in self.p.bufor], [201])

    def test_blad_listy_procesow_nie_przerywa(self):
        self.p.krok()
        self.p.lista = lambda: None
        self.krok()
        self.assertEqual(list(self.p.bufor), [])


class TestUzupelnianieCim(BazaProbnika):
    def setUp(self):
        super().setUp()
        self.p.cim = self.a.cim
        self.p.watek_cim = False                                    # zapytanie wykonane od razu, bez watku

    def test_brakujace_wiersze_zbiorczo_i_bez_ponawiania(self):
        self.p.krok()
        self.a.procesy.update({200: (100, "a.exe"), 201: (100, "b.exe"), 202: (100, "c.exe")})
        self.a.wiersze[202] = "c.exe z PEB"
        self.a.cim_wynik = {200: "a.exe " + "y" * 400}
        self.krok(6)                                                # minelo CIM_CO_S od poprzedniej proby
        self.assertEqual(self.a.cim_wywolania, [[200, 201]])
        wpisy = {e["pid"]: e for e in self.p.bufor}
        self.assertEqual((wpisy[200]["wiersz_zrodlo"], len(wpisy[200]["wiersz"])), ("cim", pr.WIERSZ_MAX))
        self.assertEqual(wpisy[201]["wiersz_zrodlo"], "niedostepny")
        self.assertEqual(wpisy[202]["wiersz_zrodlo"], "peb")
        self.krok(6)
        self.assertEqual(len(self.a.cim_wywolania), 1)

    def test_zapytania_cim_nie_czesciej_niz_co_cim_co_s(self):
        self.p.krok()
        self.a.procesy[200] = (100, "a.exe")
        self.krok(6)
        self.a.procesy[201] = (100, "b.exe")
        self.krok(1)                                                # za wczesnie na kolejne zapytanie
        self.assertEqual(len(self.a.cim_wywolania), 1)
        self.krok(5)
        self.assertEqual(len(self.a.cim_wywolania), 2)


class TestZdarzenieIZrzut(BazaProbnika):
    def log_relaya(self, przesuniecie, tekst):
        iso = datetime.fromtimestamp(BAZA + przesuniecie).isoformat(timespec="seconds")
        with open(self.korzen / "_logi" / "relay_agent_0005.log", "a", encoding="utf-8") as f:
            f.write(f"{iso} [agent_0005] {tekst}\n")

    def test_zrzut_po_10_s_z_oknem_180_s_i_liniami_relaya(self):
        self.p.krok()                                               # t = BAZA: stan wyjsciowy, usluga 500
        self.a.t = BAZA + 15
        self.a.procesy[1001] = (100, "poza_oknem.exe")             # 185 s przed zdarzeniem: poza oknem zrzutu
        self.p.krok()
        self.a.t = BAZA + 100
        self.a.procesy[1002] = (100, "w_oknie.exe")
        self.a.wiersze[1002] = "w_oknie.exe --flaga"
        self.p.krok()
        zdarzenie = BAZA + 200
        self.log_relaya(70, "rozmowa wyzwolona (gemini, kod) dla: ZAD-1; rozmowa aaa")        # 130 s: za stara
        self.log_relaya(100, "rozmowa wyzwolona (gemini, kod) dla: ZAD-2; rozmowa bbb")       # 100 s przed
        self.log_relaya(103, "ping puli claude po resecie (model x)")                         # inna linia
        self.log_relaya(205, "rozmowa wyzwolona (claude, kod) dla: ZAD-3, ZAD-4; rozmowa ccc")   # po zdarzeniu
        self.log_relaya(230, "rozmowa wyzwolona (gemini, kod) dla: ZAD-5; rozmowa ddd")       # po zrzucie
        self.a.t = zdarzenie
        self.a.usluga = 0                                           # Appinfo zniknal (zabity)
        self.p.krok()
        self.assertEqual(self.zrzuty(), [])                         # zrzut dopiero po 10 s
        self.a.t = zdarzenie + 5
        self.a.procesy[1003] = (100, "po_zdarzeniu.exe")
        self.p.krok()
        self.assertEqual(self.zrzuty(), [])
        self.a.t = zdarzenie + 10
        self.p.krok()
        pliki = self.zrzuty()
        dt = datetime.fromtimestamp(zdarzenie)
        self.assertEqual([p.name for p in pliki], [f"appinfo_{dt:%Y-%m-%d}_{dt:%H%M%S}.json"])
        dane = json.loads(pliki[0].read_text(encoding="utf-8"))
        self.assertEqual(dane["czas_zdarzenia"], dt.isoformat(timespec="milliseconds"))
        self.assertEqual((dane["pid_przed"], dane["pid_po"]), (500, 0))
        self.assertEqual([e["pid"] for e in dane["procesy"]], [1002, 1003])
        self.assertEqual(dane["procesy"][0]["wiersz"], "w_oknie.exe --flaga")
        self.assertEqual(dane["procesy"][0]["rodzic_nazwa"], "svchost.exe")
        linie = [w["linia"] for w in dane["relay_rozmowy_wyzwolone"]]
        self.assertEqual(len(linie), 2)
        self.assertIn("ZAD-2", linie[0])
        self.assertIn("ZAD-3, ZAD-4", linie[1])
        self.assertEqual(dane["relay_rozmowy_wyzwolone"][0]["plik"], "relay_agent_0005.log")
        self.assertFalse(list((self.korzen / "_logi").glob("*.tmp")))
        # probnik pracuje dalej i nie dubluje zrzutu; kolejna zmiana PID-u daje nowy zrzut
        self.a.usluga = 0
        self.krok(30)
        self.assertEqual(len(self.zrzuty()), 1)
        self.a.usluga = 800
        self.krok()
        self.a.usluga = 900                                         # usluga wstala (800) i znow zabita/odnowiona (900)
        self.krok()
        self.a.t += pr.OPOZNIENIE_S
        self.p.krok()
        self.assertEqual(len(self.zrzuty()), 2)

    def test_zmiana_pid_uslugi_na_inny_pid_tez_jest_zdarzeniem(self):
        self.p.krok()
        self.a.usluga = 777
        self.krok()
        self.assertEqual((self.p.zdarzenie["pid_przed"], self.p.zdarzenie["pid_po"]), (500, 777))

    def test_start_uslugi_i_blad_odczytu_nie_sa_zdarzeniem(self):
        self.a.usluga = 0
        self.p.krok()                                               # usluga zatrzymana w stanie wyjsciowym
        self.a.usluga = 600
        self.krok()                                                 # zwykly start uslugi
        self.assertIsNone(self.p.zdarzenie)
        self.a.usluga = None                                        # QueryServiceStatusEx sie nie udal
        self.krok()
        self.a.usluga = 600
        self.krok()
        self.assertIsNone(self.p.zdarzenie)
        self.a.t += 60
        self.p.krok()
        self.assertEqual(self.zrzuty(), [])

    def test_zdarzenie_w_trakcie_oczekiwania_nie_dubluje_zrzutu(self):
        self.p.krok()
        self.a.usluga = 0
        self.krok()
        pierwsze = dict(self.p.zdarzenie)
        self.a.usluga = 123
        self.krok()
        self.assertEqual(self.p.zdarzenie["ts"], pierwsze["ts"])
        self.a.t += pr.OPOZNIENIE_S
        self.p.krok()
        self.assertEqual(len(self.zrzuty()), 1)

    def test_brak_logow_relaya_daje_pusta_liste(self):
        self.p.krok()
        self.a.usluga = 0
        self.krok()
        self.a.t += pr.OPOZNIENIE_S
        self.p.krok()
        dane = json.loads(self.zrzuty()[0].read_text(encoding="utf-8"))
        self.assertEqual(dane["relay_rozmowy_wyzwolone"], [])


class AtrapaProbnika:
    def __init__(self, korzen, akcja=None):
        self.korzen, self.akcja, self.kroki = korzen, akcja, 0
        self.pid_w_pliku = []

    def krok(self):
        self.kroki += 1
        self.pid_w_pliku.append(pr.plik_pid(self.korzen).read_text(encoding="utf-8"))
        if self.akcja:
            self.akcja(self.kroki)


class TestPlikPidIStop(unittest.TestCase):
    def setUp(self):
        self.korzen = Path(tempfile.mkdtemp(prefix="probnik_pid_"))
        self.addCleanup(shutil.rmtree, self.korzen, ignore_errors=True)

    def test_pid_zapisany_na_czas_pracy_i_usuniety_po_zakonczeniu(self):
        at = AtrapaProbnika(self.korzen)
        kod = pr.uruchom(self.korzen, 1, probnik=at, zyje=lambda p: False, spij=lambda s: None, maks_krokow=3)
        self.assertEqual(kod, 0)
        self.assertEqual(at.kroki, 3)
        self.assertEqual(at.pid_w_pliku, [str(os.getpid())] * 3)
        self.assertFalse(pr.plik_pid(self.korzen).exists())

    def test_druga_kopia_sie_nie_uruchamia(self):
        pr.plik_pid(self.korzen).parent.mkdir(parents=True)
        pr.plik_pid(self.korzen).write_text("4242", encoding="utf-8")
        at = AtrapaProbnika(self.korzen)
        kod = pr.uruchom(self.korzen, 1, probnik=at, zyje=lambda p: p == 4242, spij=lambda s: None, maks_krokow=2)
        self.assertEqual(kod, 1)
        self.assertEqual(at.kroki, 0)
        self.assertEqual(pr.plik_pid(self.korzen).read_text(encoding="utf-8"), "4242")

    def test_nieaktualny_plik_pid_jest_przejmowany(self):
        pr.plik_pid(self.korzen).parent.mkdir(parents=True)
        pr.plik_pid(self.korzen).write_text("4242", encoding="utf-8")
        at = AtrapaProbnika(self.korzen)
        kod = pr.uruchom(self.korzen, 1, probnik=at, zyje=lambda p: False, spij=lambda s: None, maks_krokow=1)
        self.assertEqual((kod, at.kroki), (0, 1))
        self.assertEqual(at.pid_w_pliku, [str(os.getpid())])

    def test_plik_stop_konczy_petle(self):
        at = AtrapaProbnika(self.korzen, akcja=lambda n: pr.plik_stop(self.korzen).write_text("x", encoding="utf-8")
                            if n == 2 else None)
        kod = pr.uruchom(self.korzen, 1, probnik=at, zyje=lambda p: False, spij=lambda s: None)
        self.assertEqual((kod, at.kroki), (0, 2))
        self.assertFalse(pr.plik_pid(self.korzen).exists())
        self.assertFalse(pr.plik_stop(self.korzen).exists())

    def test_blad_kroku_nie_konczy_obserwacji(self):
        def akcja(n):
            if n == 1:
                raise RuntimeError("chwilowy blad")

        at = AtrapaProbnika(self.korzen, akcja=akcja)
        kod = pr.uruchom(self.korzen, 1, probnik=at, zyje=lambda p: False, spij=lambda s: None, maks_krokow=3)
        self.assertEqual((kod, at.kroki), (0, 3))
        self.assertIn("blad kroku", (self.korzen / "_logi" / "probnik_appinfo.log").read_text(encoding="utf-8"))

    def test_stop_zatrzymuje_dzialajacy_probnik(self):
        pr.plik_pid(self.korzen).parent.mkdir(parents=True)
        pr.plik_pid(self.korzen).write_text("4242", encoding="utf-8")

        def spij(_s):                                               # probnik widzi plik stop i konczy prace
            if pr.plik_stop(self.korzen).exists():
                pr.plik_pid(self.korzen).unlink()

        kod = pr.zatrzymaj(self.korzen, czekaj_s=2, zyje=lambda p: True, spij=spij)
        self.assertEqual(kod, 0)
        self.assertTrue(pr.plik_stop(self.korzen).exists())

    def test_stop_gdy_probnik_nie_reaguje(self):
        pr.plik_pid(self.korzen).parent.mkdir(parents=True)
        pr.plik_pid(self.korzen).write_text("4242", encoding="utf-8")
        self.assertEqual(pr.zatrzymaj(self.korzen, czekaj_s=0.3, zyje=lambda p: True, spij=lambda s: None), 1)

    def test_stop_bez_dzialajacego_probnika(self):
        self.assertEqual(pr.zatrzymaj(self.korzen, zyje=lambda p: True), 0)         # brak pliku PID
        pr.plik_pid(self.korzen).parent.mkdir(parents=True)
        pr.plik_pid(self.korzen).write_text("4242", encoding="utf-8")
        self.assertEqual(pr.zatrzymaj(self.korzen, zyje=lambda p: False), 0)        # nieaktualny plik PID
        self.assertFalse(pr.plik_pid(self.korzen).exists())
        self.assertFalse(pr.plik_stop(self.korzen).exists())

    def test_argumenty(self):
        self.assertEqual(pr.main(["--godzin", "0", "--korzen", str(self.korzen)]), 2)
        self.assertEqual(pr.main(["--stop", "--korzen", str(self.korzen)]), 0)


@unittest.skipUnless(sys.platform == "win32", "odczyt procesow przez API Windows")
class TestPrawdziwyOdczyt(unittest.TestCase):
    """Krotki odczyt na prawdziwym systemie (bez czekania na zdarzenie)."""

    def test_lista_procesow_zawiera_biezacy_proces(self):
        lista = pr.lista_procesow()
        self.assertIsNotNone(lista)
        self.assertGreater(len(lista), 10)
        ppid, nazwa = lista[os.getpid()]
        self.assertTrue(nazwa.lower().startswith("python"), nazwa)
        self.assertEqual(ppid, os.getppid())

    def test_wiersz_polecen_biezacego_procesu(self):
        wiersz = pr.wiersz_polecen_peb(os.getpid())
        if sys.maxsize <= 2 ** 32:
            self.assertIsNone(wiersz)
        else:
            self.assertTrue(wiersz and "python" in wiersz.lower(), wiersz)

    def test_pid_uslugi_nie_zglasza_wyjatku(self):
        pid = pr.pid_uslugi()
        self.assertTrue(pid is None or (isinstance(pid, int) and pid >= 0))
        self.assertIsNone(pr.pid_uslugi("NieMaTakiejUslugi123"))

    def test_probnik_na_prawdziwych_zrodlach(self):
        korzen = Path(tempfile.mkdtemp(prefix="probnik_real_"))
        self.addCleanup(shutil.rmtree, korzen, ignore_errors=True)
        p = pr.Probnik(korzen, cim=None)
        p.krok()
        p.krok()
        self.assertIsNone(p.zdarzenie)


if __name__ == "__main__":
    unittest.main()
