"""Testy panelu kolejki (panel.py i wywolanie z relay_antigravity.py).

Wszystko na atrapach w katalogu tymczasowym z symulowanym zegarem, bez sieci i bez prawdziwego korzenia.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

KOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOD))
import czekaj  # noqa: E402
import panel  # noqa: E402
import relay_antigravity as relay  # noqa: E402
import wiadra  # noqa: E402


def zapisz(sciezka, tresc):
    sciezka = Path(sciezka)
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    sciezka.write_text(tresc, encoding="utf-8")


def iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class WalidatorHtml(HTMLParser):
    """Sprawdza skladnie HTML i zlicza kluczowe znaczniki bez zewnetrznych bibliotek."""

    def __init__(self):
        super().__init__()
        self.meta_refresh = False
        self.svg = 0
        self.tytul = False
        self._w_tytule = False

    def handle_starttag(self, tag, attrs):
        mapa = dict(attrs)
        if tag == "meta" and mapa.get("http-equiv", "").lower() == "refresh" and mapa.get("content") == "60":
            self.meta_refresh = True
        elif tag == "svg":
            self.svg += 1
        elif tag == "title":
            self._w_tytule = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._w_tytule = False

    def handle_data(self, data):
        if self._w_tytule and data.strip():
            self.tytul = True


class BazaPanelu(unittest.TestCase):
    AGENT = "agent_0015"
    AGENT2 = "agent_0006"
    TERAZ = 1_796_212_800.0  # 2026-12-02 ok. poludnia (symulowany zegar)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test_panel_"))
        self.korzen = self.tmp / "korzen"
        self.lane = self.korzen / self.AGENT
        self.lane2 = self.korzen / self.AGENT2
        (self.lane / "input").mkdir(parents=True)
        (self.lane / "output").mkdir(parents=True)
        (self.lane2 / "input").mkdir(parents=True)
        (self.lane2 / "output").mkdir(parents=True)
        (self.korzen / "_logi").mkdir(parents=True)
        self.konto_a = self.tmp / "claude_a"
        self.konto_a.mkdir()
        self.cfg_wyk = {
            "kolejnosc": ["subskrypcja", "antigravity", "api"],
            "wlaczone": {"antigravity": True, "subskrypcja": True, "api": True},
            "subskrypcja": {
                "konto": "A",
                "konta": {"A": {"config_dir": str(self.konto_a)}},
                "model_domyslny": "opus",
                "timeout_min": 90,
                "terminal": "zawsze",
            },
            "api": {"model_domyslny": "opus", "max_usd": 20.0, "terminal": "zawsze"},
            "wiadra": {
                "antigravity": {"pojemnosc": 6, "odnowa_min": 20},
                "subskrypcja": {"rownolegle": 3},
                "api": {"rownolegle": 2, "dzienny_limit_usd": 40.0},
                "termika": {"prog_c": 88.0, "wlaczona": True},
                "lokalne": {"max_razem": 3},
                "max_czekanie_min": 60,
            },
        }
        zapisz(self.korzen / "_narzedzia" / "wykonawcy.json", json.dumps(self.cfg_wyk))
        zapisz(
            self.korzen / "_narzedzia" / "pasy.json",
            json.dumps({"pasy": {self.AGENT: {"bez_repo": True}, self.AGENT2: {"bez_repo": True}}}),
        )
        self.ustaw_puls(self.lane, self.TERAZ - 10)
        self.zywych = {101, 102, 103, 201, 202, 301}
        p_pid = mock.patch.object(wiadra, "PID_ZYJE", side_effect=lambda pid: pid in self.zywych)
        p_pid.start()
        self.addCleanup(p_pid.stop)
        p_cz = mock.patch.object(czekaj, "KORZEN", self.korzen)
        p_cz.start()
        self.addCleanup(p_cz.stop)
        p_pk = mock.patch.object(panel, "KORZEN", self.korzen)
        p_pk.start()
        self.addCleanup(p_pk.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ustaw_puls(self, lane, ts):
        plik = lane / "relay.puls"
        zapisz(plik, iso(ts) + "\n")
        os.utime(plik, (ts, ts))

    def ustaw_termike(self, temp_c, cpu_proc=35, dlawienie=False, wiek_s=15):
        zapisz(
            wiadra.plik_termiki(self.korzen),
            json.dumps({
                "temp_c": temp_c, "dlawienie": dlawienie, "cpu_proc": cpu_proc,
                "strefa": "TZ01", "blad": None, "ts": self.TERAZ - wiek_s,
            }),
        )

    def sprawdz_brak_sieci(self, tresc):
        trafienia = re.findall(r"https?://[^\s\"'<>]+", tresc, re.I)
        self.assertEqual(trafienia, [], f"znaleziono zewnetrzne adresy w HTML: {trafienia}")


class TestGeneratorPanelu(BazaPanelu):
    def test_wiadra_puste_poprawny_html_bez_zasobow_zewnetrznych(self):
        self.ustaw_termike(62.0, cpu_proc=18)
        cel = panel.zapisz_panel(self.korzen, teraz=self.TERAZ)
        self.assertEqual(cel, self.korzen / "_logi" / "stan.html")
        tresc = cel.read_text(encoding="utf-8")

        wal = WalidatorHtml()
        wal.feed(tresc)
        self.assertTrue(wal.meta_refresh)
        self.assertTrue(wal.tytul)
        self.assertGreaterEqual(wal.svg, 2)
        self.sprawdz_brak_sieci(tresc)

        self.assertIn("prefers-color-scheme: dark", tresc)
        self.assertIn("0 / 3", tresc)
        self.assertIn("0 / 6 żetonów", tresc)
        self.assertIn("0 / 2", tresc)
        self.assertIn("62 °C / próg 88 °C", tresc)
        self.assertIn("CPU: <strong>18%</strong>", tresc)
        self.assertIn("bezpiecznik OK", tresc)
        self.assertIn("Brak paczek w toku.", tresc)
        self.assertIn("Brak paczek czekających.", tresc)
        self.assertIn("data-gen-ms=", tresc)
        self.assertIn("300000", tresc)

    def test_wiadra_pelne_paczki_w_toku_i_czekajace_bez_tresci_paczki(self):
        self.ustaw_termike(84.0, cpu_proc=78)
        # Antigravity: wszystkie 6 zetonow zajete
        zapisz(wiadra.plik_stanu(self.korzen), json.dumps({
            "antigravity": {"zetony": 0, "od": self.TERAZ - 5 * 60},
            "czekajace": {f"{self.AGENT2}/ZAD-WAIT-1": {"pid": 301, "od": self.TERAZ - 12 * 60}},
        }))
        # Subskrypcja w toku (2 paczki) + API w toku (1 paczka) + bramka.lock
        for pid, wyk, konto, proc, min_temu in (
            ("ZAD-SUB-1", "subskrypcja", "A", 101, 22),
            ("ZAD-SUB-2", "subskrypcja", "A", 102, 8),
            ("ZAD-API-1", "api", None, 201, 15),
        ):
            folder = self.lane / "input" / pid
            zapisz(folder / "PACZKA.md", f"# {pid}\nTAJNA_TRESC_NIE_NA_PANEL_{pid}\n")
            zapisz(folder / wiadra.ZNACZNIK_API, json.dumps({
                "wykonawca": wyk, "konto": konto, "pid": proc,
                "start": self.TERAZ - min_temu * 60, "lokalna": wyk == "subskrypcja",
            }))
        # Antigravity w toku (ROZMOWA_TRWA)
        ag_dir = self.lane2 / "input" / "ZAD-AG-1"
        zapisz(ag_dir / "PACZKA.md", "SEKRETNY_OPIS_AG")
        zapisz(ag_dir / wiadra.ZNACZNIK_ANTIGRAVITY, json.dumps({
            "wykonawca": "antigravity", "rozmowa": "conv-1", "model": "gemini-4-neon-high",
            "start": self.TERAZ - 9 * 60,
        }))
        # Paczka czekajaca z GOTOWA
        czek_dir = self.lane / "input" / "ZAD-QUE-1"
        zapisz(czek_dir / "PACZKA.md", "SEKRETNY_OPIS_CZEKA")
        gotowa = czek_dir / "GOTOWA"
        zapisz(gotowa, "")
        os.utime(gotowa, (self.TERAZ - 4 * 60, self.TERAZ - 4 * 60))
        # Aktywna bramka
        br_lock = self.korzen / "_logi" / "bramka.lock"
        zapisz(br_lock, "999")
        os.utime(br_lock, (self.TERAZ - 60, self.TERAZ - 60))

        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        self.sprawdz_brak_sieci(tresc)
        self.assertIn("6 / 6 żetonów", tresc)
        self.assertIn("następny żeton za ok. <strong>15 min</strong>", tresc)
        self.assertIn("3 / 3", tresc)  # praca lokalna (2 subskrypcje + bramka)
        self.assertIn("bramka testów: <strong>trwa</strong>", tresc)
        for pid in ("ZAD-SUB-1", "ZAD-SUB-2", "ZAD-API-1", "ZAD-AG-1", "ZAD-WAIT-1", "ZAD-QUE-1"):
            self.assertIn(pid, tresc)
        self.assertNotIn("TAJNA_TRESC_NIE_NA_PANEL", tresc)
        self.assertNotIn("SEKRETNY_OPIS", tresc)

    def test_pula_wyczerpana_i_bezpiecznik_aktywny(self):
        self.ustaw_termike(93.5, cpu_proc=94, dlawienie=True)
        do_g = self.TERAZ + 90 * 60
        do_c = self.TERAZ + 150 * 60
        zapisz(self.korzen / "_logi" / "pule.json", json.dumps({
            "gemini": {"rodzaj": "5h", "do": iso(do_g)},
            "claude": {"rodzaj": "5h", "do": iso(do_c)},
        }))
        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        self.sprawdz_brak_sieci(tresc)
        self.assertIn("pule wyczerpane", tresc)
        self.assertIn("obie pule wyczerpane", tresc)
        self.assertIn(datetime.fromtimestamp(do_g).strftime("%H:%M"), tresc)
        self.assertIn(datetime.fromtimestamp(do_c).strftime("%H:%M"), tresc)
        self.assertIn("BEZPIECZNIK DZIAŁA", tresc)
        self.assertIn("dławienie CPU", tresc)
        self.assertIn("94%", tresc)

    def test_zapis_atomowy_i_historia_przycinana_do_48h(self):
        self.ustaw_termike(71.0, cpu_proc=40)
        hist_plik = panel.plik_historii(self.korzen)
        stare = [
            {"ts": self.TERAZ - 50 * 3600, "czas": iso(self.TERAZ - 50 * 3600), "temp_c": 55.0},
            {"ts": self.TERAZ - (48 * 3600 + 10), "czas": iso(self.TERAZ - (48 * 3600 + 10)), "temp_c": 56.0},
            {"ts": self.TERAZ - 47 * 3600, "czas": iso(self.TERAZ - 47 * 3600), "temp_c": 65.0},
            {"ts": self.TERAZ - 2 * 3600, "czas": iso(self.TERAZ - 2 * 3600), "temp_c": 73.0},
        ]
        zapisz(hist_plik, "\n".join(json.dumps(x) for x in stare) + "\nniepoprawny json\n")

        podmiany = []
        prawdziwe_replace = os.replace

        def sledz_replace(src, dst):
            podmiany.append((Path(src).name, Path(dst).name))
            return prawdziwe_replace(src, dst)

        with mock.patch("os.replace", side_effect=sledz_replace):
            panel.zapisz_panel(self.korzen, teraz=self.TERAZ)

        cele = [dst for _, dst in podmiany]
        self.assertIn("stan.html", cele)
        self.assertIn("historia_stanu.jsonl", cele)
        reszki_tmp = list((self.korzen / "_logi").glob("*.tmp"))
        self.assertEqual(reszki_tmp, [])

        wiersze = [json.loads(l) for l in hist_plik.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(wiersze), 3)
        self.assertEqual([w["temp_c"] for w in wiersze], [65.0, 73.0, 71.0])
        ostatni = wiersze[-1]
        self.assertIn("antigravity", ostatni)
        self.assertIn("subskrypcja", ostatni)
        self.assertIn("api", ostatni)
        self.assertIn("lokalne", ostatni)
        self.assertEqual(ostatni["cpu_proc"], 40)
        self.assertFalse(ostatni["bezpiecznik"])

    def test_historia_24h_wykres_bramki_i_filtr_pingow(self):
        self.ustaw_termike(76.0, cpu_proc=50)
        # Probki temperatury z ostatnich 24 h do wykresu linii
        zapisz(panel.plik_historii(self.korzen), "\n".join(json.dumps({
            "ts": self.TERAZ - h * 3600, "czas": iso(self.TERAZ - h * 3600), "temp_c": 60.0 + h,
        }) for h in (12, 6, 1)) + "\n")
        # Logi pula_*.log: wazne, ping, brak wykonawcy, limit, starsze niz 24 h
        wpisy_15 = [
            {"czas": iso(self.TERAZ - 3 * 3600), "wykonawca": "antigravity", "paczki": ["T-1", "T-2"]},
            {"czas": iso(self.TERAZ - 2 * 3600), "wykonawca": "subskrypcja", "konto": "A", "paczki": ["T-3"]},
            {"czas": iso(self.TERAZ - 1 * 3600), "wykonawca": "api", "paczki": ["T-4"], "koszt_usd": 3.5},
            {"czas": iso(self.TERAZ - 1 * 3600), "wykonawca": "antigravity", "paczki": ["T-PING"], "ping": True},
            {"czas": iso(self.TERAZ - 1 * 3600), "paczki": ["T-BEZ-WYK"]},
            {"czas": iso(self.TERAZ - 1 * 3600), "wykonawca": "antigravity", "paczki": ["T-LIM"], "limit": True},
            {"czas": iso(self.TERAZ - 30 * 3600), "wykonawca": "api", "paczki": ["T-STARA"], "koszt_usd": 99.0},
        ]
        zapisz(self.korzen / "_logi" / f"pula_{self.AGENT}.log", "\n".join(json.dumps(x) for x in wpisy_15) + "\n")
        wpisy_06 = [
            {"czas": iso(self.TERAZ - 4 * 3600), "wykonawca": "api", "paczki": ["T-5"], "koszt_usd": 2.25},
        ]
        zapisz(self.korzen / "_logi" / f"pula_{self.AGENT2}.log", "\n".join(json.dumps(x) for x in wpisy_06) + "\n")
        # Bramki w output/*/AUTO.json (2 zielone, 1 czerwona z 24 h + 1 stara zielona > 24 h)
        for pas_dir, nazwa, status, wiek_h in (
            (self.lane, "T-1_2026-12-02", "zielona", 3),
            (self.lane, "T-3_2026-12-02", "czerwona", 2),
            (self.lane2, "T-5_2026-12-02", "zielona", 4),
            (self.lane2, "T-OLD_2026-11-30", "zielona", 30),
        ):
            zapisz(pas_dir / "output" / nazwa / "AUTO.json", json.dumps({
                "bramka": status, "koniec": iso(self.TERAZ - wiek_h * 3600),
            }))

        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        self.sprawdz_brak_sieci(tresc)
        self.assertIn("<rect ", tresc)
        self.assertIn("<polyline ", tresc)
        self.assertIn("5.75 USD", tresc)  # 3.5 + 2.25, bez 99.0 sprzed 30 h
        self.assertIn('class="stat-v">5</span>', tresc)  # 2 + 1 + 1 + 1 = 5 paczek
        self.assertIn("Antigravity: <strong>2</strong>", tresc)
        self.assertIn("API: <strong>2</strong>", tresc)
        self.assertIn("subskrypcja A: <strong>1</strong>", tresc)
        self.assertIn(f"{self.AGENT}: <strong>4</strong>", tresc)
        self.assertIn(f"{self.AGENT2}: <strong>1</strong>", tresc)
        self.assertIn('<span class="txt-ok">2</span> / <span class="txt-err">1</span>', tresc)

    def test_cli_reczne_uruchomienie(self):
        self.ustaw_termike(60.0)
        kod = panel.main(["--korzen", str(self.korzen)])
        self.assertEqual(kod, 0)
        self.assertTrue(panel.plik_html(self.korzen).is_file())
        self.assertTrue(panel.plik_historii(self.korzen).is_file())


class CzytnikSlupkow(HTMLParser):
    """Zbiera z wykresu 24 h slupki <g class="bar">: tytul, warstwy (rect), liczby w warstwach i sume nad slupkiem."""

    def __init__(self):
        super().__init__()
        self.slupki = []
        self._biezacy = None
        self._tekst = None
        self._w_tytule = False

    def handle_starttag(self, tag, attrs):
        mapa = dict(attrs)
        klasy = (mapa.get("class") or "").split()
        if tag == "g" and "bar" in klasy:
            self._biezacy = {"godz": mapa.get("data-godz"), "tytul": "", "warstwy": {}, "kolory": {},
                             "liczby": {}, "kolory_liczb": {}, "suma": None, "teraz": "bar-now" in klasy}
            self.slupki.append(self._biezacy)
        elif self._biezacy is None:
            return
        elif tag == "title":
            self._w_tytule = True
        elif tag == "rect":
            self._biezacy["warstwy"][mapa["data-wyk"]] = int(mapa["data-ile"])
            self._biezacy["kolory"][mapa["data-wyk"]] = mapa["fill"]
        elif tag == "text":
            self._tekst = mapa

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "g":
            self._biezacy = None
        elif tag == "title":
            self._w_tytule = False
        elif tag == "text":
            self._tekst = None

    def handle_data(self, data):
        if self._biezacy is None:
            return
        if self._w_tytule:
            self._biezacy["tytul"] += data
        elif self._tekst is not None:
            if self._tekst.get("class") == "bar-num":
                self._biezacy["liczby"][self._tekst["data-wyk"]] = int(data)
                self._biezacy["kolory_liczb"][self._tekst["data-wyk"]] = self._tekst["fill"]
            elif self._tekst.get("class") == "bar-sum":
                self._biezacy["suma"] = int(data)


class TestLiczbyNaSlupkach(BazaPanelu):
    """ZAD-1141-b: liczby w warstwach, suma nad slupkiem, linia „Razem” i <title> przy malej warstwie."""

    def wpis(self, godz_temu, wykonawca, ile, **dodatkowe):
        w = {"czas": iso(self.TERAZ - godz_temu * 3600), "wykonawca": wykonawca,
             "paczki": [f"T-{wykonawca}-{godz_temu}-{n}" for n in range(ile)]}
        w.update(dodatkowe)
        return w

    def przygotuj_logi(self):
        # slupek A (2,5 h temu): subskrypcja 5 + 3, Antigravity 2 -> razem 10
        # slupek B (5,5 h temu): subskrypcja 12, Antigravity 7, API 1 (mala warstwa) -> razem 20 (maksimum)
        # slupek C (13,5 h temu): wykonawca spoza listy ("inne") 1 (mala warstwa)
        wpisy_15 = [
            self.wpis(2.5, "subskrypcja", 5, konto="A"),
            self.wpis(2.5, "subskrypcja", 3, konto="A"),
            self.wpis(2.5, "antigravity", 2),
            self.wpis(2.5, "antigravity", 4, ping=True),
            self.wpis(5.5, "subskrypcja", 12, konto="A"),
            self.wpis(13.5, "lokalny", 1),
        ]
        wpisy_06 = [
            self.wpis(5.5, "antigravity", 7),
            self.wpis(5.5, "api", 1, koszt_usd=0.5),
            self.wpis(30, "api", 9, koszt_usd=1.0),
        ]
        zapisz(self.korzen / "_logi" / f"pula_{self.AGENT}.log", "\n".join(json.dumps(x) for x in wpisy_15) + "\n")
        zapisz(self.korzen / "_logi" / f"pula_{self.AGENT2}.log", "\n".join(json.dumps(x) for x in wpisy_06) + "\n")

    def godz_slupka(self, godz_temu):
        """Podpis slupka = pelna godzina zegarowa, w ktorej lezy czas wpisu."""
        return datetime.fromtimestamp(self.TERAZ - godz_temu * 3600).strftime("%H:00")

    def wczytaj_slupki(self, tresc):
        czytnik = CzytnikSlupkow()
        czytnik.feed(tresc)
        return {s["godz"]: s for s in czytnik.slupki}

    def test_liczby_warstw_i_sumy_zgodne_z_logami(self):
        self.ustaw_termike(60.0)
        self.przygotuj_logi()
        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        self.sprawdz_brak_sieci(tresc)
        slupki = self.wczytaj_slupki(tresc)
        self.assertEqual(len(slupki), 3)

        a = slupki[self.godz_slupka(2.5)]
        self.assertEqual(a["warstwy"], {"subskrypcja": 8, "antigravity": 2})
        self.assertEqual(a["liczby"], {"subskrypcja": 8, "antigravity": 2})
        self.assertEqual(a["suma"], 10)
        self.assertEqual(a["tytul"], f"{self.godz_slupka(2.5)} – subskrypcja 8, Antigravity 2, razem 10")

        b = slupki[self.godz_slupka(5.5)]
        self.assertEqual(b["warstwy"], {"subskrypcja": 12, "antigravity": 7, "api": 1})
        self.assertEqual(b["suma"], 20)
        self.assertEqual(b["liczby"], {"subskrypcja": 12, "antigravity": 7})  # API 1: za niska warstwa
        self.assertEqual(b["tytul"], f"{self.godz_slupka(5.5)} – subskrypcja 12, Antigravity 7, API 1, razem 20")

        c = slupki[self.godz_slupka(13.5)]
        self.assertEqual(c["warstwy"], {"inne": 1})
        self.assertEqual(c["liczby"], {})
        self.assertEqual(c["suma"], 1)
        self.assertEqual(c["tytul"], f"{self.godz_slupka(13.5)} – inne 1, razem 1")

        for s in slupki.values():
            self.assertEqual(sum(s["warstwy"].values()), s["suma"])

    def test_linia_razem_nad_wykresem_i_legenda(self):
        self.ustaw_termike(60.0)
        self.przygotuj_logi()
        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        oczekiwana = "<strong>Razem: 31</strong> (subskrypcja 20, Antigravity 9, API 1, inne 1)"
        self.assertEqual(tresc.count("Razem: "), 1)
        self.assertIn(oczekiwana, tresc)
        sekcja = tresc[tresc.index("<h2>Ostatnie 24 h</h2>"):]
        self.assertLess(sekcja.index("Razem: 31"), sekcja.index("<svg"))
        legenda = re.search(r'<div class="legend">(.*?)</div>', tresc).group(1)
        for kat in ("subskrypcja", "antigravity", "api", "inne"):
            self.assertIn(panel.KOLORY_WYKONAWCOW[kat], legenda)
            self.assertIn(panel.ETYKIETY_WYKONAWCOW[kat], legenda)
        # kolory warstw = kolory legendy
        for s in self.wczytaj_slupki(tresc).values():
            for kat, kolor in s["kolory"].items():
                self.assertEqual(kolor, panel.KOLORY_WYKONAWCOW[kat])

    def test_linia_razem_bez_paczek_i_bez_inne_w_legendzie(self):
        self.ustaw_termike(60.0)
        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        self.assertIn("<strong>Razem: 0</strong> (subskrypcja 0, Antigravity 0, API 0)", tresc)
        self.assertEqual(self.wczytaj_slupki(tresc), {})
        legenda = re.search(r'<div class="legend">(.*?)</div>', tresc).group(1)
        self.assertNotIn(panel.KOLORY_WYKONAWCOW["inne"], legenda)
        self.assertIn("Brak skończonych paczek w ostatnich 24 h", tresc)

    def test_kontrast_liczb_na_warstwach(self):
        self.ustaw_termike(60.0)
        self.przygotuj_logi()
        tresc = panel.zapisz_panel(self.korzen, teraz=self.TERAZ).read_text(encoding="utf-8")
        sprawdzone = 0
        for s in self.wczytaj_slupki(tresc).values():
            for kat, kolor_txt in s["kolory_liczb"].items():
                tlo = s["kolory"][kat]
                inny = panel.TEKST_CIEMNY if kolor_txt == panel.TEKST_JASNY else panel.TEKST_JASNY
                self.assertGreaterEqual(panel._kontrast(kolor_txt, tlo), panel._kontrast(inny, tlo))
                self.assertGreaterEqual(panel._kontrast(kolor_txt, tlo), 3.0)
                sprawdzone += 1
        self.assertEqual(sprawdzone, 4)
        # kolor liczby nie zalezy od motywu (stala wartosc fill), suma nad slupkiem ma kolor tekstu motywu
        for kat, kolor in panel.KOLORY_WYKONAWCOW.items():
            self.assertGreaterEqual(panel._kontrast(panel._kolor_tekstu_na(kolor), kolor), 3.0, kat)
        self.assertIn(".bar-sum { fill: var(--text);", tresc)


RE_PODPIS_OSI = re.compile(r'<text x="([\d.]+)" y="\d+" text-anchor="middle" class="axis[^"]*">([^<]+)</text>')


class TestSlupkiPelneGodziny(BazaPanelu):
    """ZAD-1141-c: slupki 24 h = pelne godziny zegarowe, biezaca niepelna godzina jako ostatni slupek."""

    @staticmethod
    def czas(godz, minuta=0, sekunda=0, dzien=2):
        return datetime(2026, 12, dzien, godz, minuta, sekunda).timestamp()

    def zapisz_log(self, wpisy):
        linie = [
            json.dumps({"czas": iso(ts), "wykonawca": "subskrypcja", "konto": "A",
                        "paczki": [f"T-{int(ts)}-{n}" for n in range(ile)]})
            for ts, ile in wpisy
        ]
        zapisz(self.korzen / "_logi" / f"pula_{self.AGENT}.log", "\n".join(linie) + "\n")

    def slupki_html(self, teraz):
        tresc = panel.zapisz_panel(self.korzen, teraz=teraz).read_text(encoding="utf-8")
        czytnik = CzytnikSlupkow()
        czytnik.feed(tresc)
        return tresc, [(s["godz"], s["suma"], s["teraz"]) for s in czytnik.slupki]

    def test_dwa_wygenerowania_w_tej_samej_godzinie_daja_te_same_pelne_slupki(self):
        self.ustaw_termike(60.0)
        self.zapisz_log([
            (self.czas(5, 10), 2), (self.czas(5, 49), 1), (self.czas(6, 30), 4),
            (self.czas(13, 55), 1), (self.czas(14, 20), 1), (self.czas(14, 49, 30), 1),
        ])  # 14:49:30 jest poza tolerancja 60 s od 14:48, wiec wchodzi dopiero o 14:50
        t1, t2 = self.czas(14, 48), self.czas(14, 50)
        h1 = panel.zbierz_historie_24h(self.korzen, t1)
        h2 = panel.zbierz_historie_24h(self.korzen, t2)
        self.assertEqual(len(h1["slupki"]), 25)
        self.assertEqual(h1["godziny"], h2["godziny"])
        self.assertEqual(h1["slupki"][:-1], h2["slupki"][:-1])
        self.assertEqual(h1["slupki"][-1]["subskrypcja"], 1)
        self.assertEqual(h2["slupki"][-1]["subskrypcja"], 2)  # paczka z 14:49:30 tylko w biezacej godzinie

        _, s1 = self.slupki_html(t1)
        _, s2 = self.slupki_html(t2)
        pelne1 = [s for s in s1 if not s[2]]
        self.assertEqual(pelne1, [s for s in s2 if not s[2]])
        self.assertEqual(pelne1, [("05:00", 3, False), ("06:00", 4, False), ("13:00", 1, False)])
        self.assertEqual([s for s in s1 if s[2]], [("14:00", 1, True)])
        self.assertEqual([s for s in s2 if s[2]], [("14:00", 2, True)])

    def test_paczka_z_konca_godziny_i_z_poczatku_nastepnej(self):
        self.ustaw_termike(60.0)
        self.zapisz_log([(self.czas(5, 59, 30), 1), (self.czas(6, 0, 10), 2)])
        _, slupki = self.slupki_html(self.czas(14, 48))
        self.assertEqual(slupki, [("05:00", 1, False), ("06:00", 2, False)])

    def test_zmiana_godziny_przesuwa_wykres_o_jeden_slupek(self):
        self.ustaw_termike(60.0)
        self.zapisz_log([
            (self.czas(14, 30, dzien=1), 1), (self.czas(15, 10, dzien=1), 2), (self.czas(9, 40), 3),
            (self.czas(14, 5), 1), (self.czas(14, 58), 1), (self.czas(15, 0, 30), 5),
        ])
        t1, t2 = self.czas(14, 59), self.czas(15, 1)
        h1 = panel.zbierz_historie_24h(self.korzen, t1)
        h2 = panel.zbierz_historie_24h(self.korzen, t2)
        self.assertEqual(h2["godziny"], [g + 3600 for g in h1["godziny"]])
        self.assertEqual(h2["slupki"][:24], h1["slupki"][1:])
        self.assertEqual(h2["slupki"][24]["subskrypcja"], 5)

        tresc1, s1 = self.slupki_html(t1)
        tresc2, s2 = self.slupki_html(t2)
        self.assertEqual(s1, [("14:00", 1, False), ("15:00", 2, False), ("09:00", 3, False), ("14:00", 2, True)])
        self.assertEqual(s2, [("15:00", 2, False), ("09:00", 3, False), ("14:00", 2, False), ("15:00", 5, True)])
        self.assertIn("<strong>Razem: 8</strong>", tresc1)
        self.assertIn("<strong>Razem: 12</strong>", tresc2)

    def test_razem_rowne_slupkom_i_wspolna_os_pelnych_godzin(self):
        self.ustaw_termike(60.0)
        self.zapisz_log([
            (self.czas(13, 59, 59, dzien=1), 7),  # przed pierwszym slupkiem (14:00 wczoraj): poza wykresem
            (self.czas(14, 0, 0, dzien=1), 1),
            (self.czas(14, 30), 2),
        ])
        teraz = self.czas(14, 48)
        zapisz(panel.plik_historii(self.korzen), "\n".join(json.dumps({
            "ts": teraz - m * 60, "czas": iso(teraz - m * 60), "temp_c": 60.0 + m / 60,
        }) for m in (600, 120, 5)) + "\n")
        tresc, slupki = self.slupki_html(teraz)
        self.assertEqual(slupki, [("14:00", 1, False), ("14:00", 2, True)])
        self.assertIn("<strong>Razem: 3</strong> (subskrypcja 3, Antigravity 0, API 0)", tresc)
        self.assertIn('class="stat-v">3</span>', tresc)
        self.assertIn("subskrypcja A: <strong>3</strong>", tresc)

        svg = re.findall(r"<svg .*?</svg>", tresc)
        self.assertEqual(len(svg), 2)
        os_slupkow = RE_PODPIS_OSI.findall(svg[0])
        self.assertEqual(os_slupkow, RE_PODPIS_OSI.findall(svg[1]))
        self.assertEqual([p for _, p in os_slupkow],
                         ["15:00", "18:00", "21:00", "00:00", "03:00", "06:00", "09:00", "12:00", "teraz"])
        self.assertIn('<g class="bar bar-now"', tresc)
        self.assertIn(".bar-now rect { opacity: .55; }", tresc)


class TestPanelZRelaya(BazaPanelu):
    def setUp(self):
        super().setUp()
        p_korz = mock.patch.object(relay, "KORZEN", self.korzen)
        p_korz.start()
        self.addCleanup(p_korz.stop)
        p_pasy = mock.patch.object(relay, "PASY", self.korzen / "_narzedzia" / "pasy.json")
        p_pasy.start()
        self.addCleanup(p_pasy.stop)
        p_ping = mock.patch("okna_pul.sprawdz_i_pinguj", return_value=None)
        p_ping.start()
        self.addCleanup(p_ping.stop)

    def test_relay_wola_generator_najwyzej_raz_na_50s(self):
        self.ustaw_termike(68.0)
        wywolania = []
        prawdziwy = panel.zapisz_panel

        def licz(korzen, teraz=None):
            wywolania.append(teraz)
            return prawdziwy(korzen, teraz=teraz)

        zegar = [self.TERAZ]
        with mock.patch.object(panel, "zapisz_panel", side_effect=licz), \
                mock.patch.object(relay.time, "time", side_effect=lambda: zegar[0]):
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(len(wywolania), 1)
            self.assertTrue(panel.plik_html(self.korzen).is_file())

            # +20 s i +49 s (takze z innego pasa): nie generuje ponownie
            zegar[0] = self.TERAZ + 20
            self.assertEqual(relay.main(["--agent", self.AGENT2]), 0)
            zegar[0] = self.TERAZ + 49
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(len(wywolania), 1)

            # +50 s: generuje ponownie
            zegar[0] = self.TERAZ + 50
            self.assertEqual(relay.main(["--agent", self.AGENT2]), 0)
            self.assertEqual(len(wywolania), 2)

            # +51 s: znowu w oknie 50 s -> pomija
            zegar[0] = self.TERAZ + 51
            self.assertEqual(relay.main(["--agent", self.AGENT]), 0)
            self.assertEqual(len(wywolania), 2)

    def test_dry_run_nie_zapisuje_panelu(self):
        with mock.patch.object(panel, "odswiez_jesli_trzeba") as m_ods:
            self.assertEqual(relay.main(["--agent", self.AGENT, "--dry-run"]), 0)
            m_ods.assert_not_called()
        self.assertFalse(panel.plik_html(self.korzen).exists())

    def test_zajeta_blokada_panelu_pomija_bez_czekania(self):
        zapisz(panel.plik_blokady(self.korzen), "inny:1:1")
        with mock.patch.object(panel, "zapisz_panel") as m_zap:
            self.assertFalse(panel.odswiez_jesli_trzeba(self.korzen, teraz=self.TERAZ))
            m_zap.assert_not_called()

    def test_wyjatek_w_generatorze_nie_przerywa_relaya(self):
        with mock.patch.object(panel, "zapisz_panel", side_effect=RuntimeError("awaria panelu")):
            kod = relay.main(["--agent", self.AGENT])
        self.assertEqual(kod, 0)
        log_plik = self.korzen / "_logi" / f"relay_{self.AGENT}.log"
        linie = [l for l in log_plik.read_text(encoding="utf-8").splitlines() if "panel:" in l]
        self.assertEqual(len(linie), 1)
        self.assertIn("RuntimeError: awaria panelu", linie[0])


if __name__ == "__main__":
    unittest.main()
