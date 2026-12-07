"""Panel kolejki: jedna strona HTML ze stanem wiader, paczkami i historia 24 h.

Generuje <korzen>/_logi/stan.html (zapis atomowy, odswiezanie w przegladarce co 60 s, bez sieci)
oraz dopisuje probke stanu do <korzen>/_logi/historia_stanu.jsonl (przycinana do 48 h).
Dane wiader pochodza wprost z wiadra.py (tych samych funkcji, z ktorych korzysta zlec.py --stan).

Uzycie reczne:
    python -I panel.py [--korzen <katalog kolejki>]
"""
import argparse
import html
import json
import math
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ustawienia  # noqa: E402
import eksport  # noqa: E402
import okna_pul  # noqa: E402
import wiadra  # noqa: E402

KORZEN = ustawienia.KORZEN
ODSTEP_ODSWIEZENIA_S = 50
BLOKADA_MAX_S = 60
HISTORIA_MAX_S = 48 * 3600
OKNO_24H_S = 24 * 3600
GODZINA_S = 3600
PELNE_GODZINY = 24  # pelne godziny zegarowe na wykresie; po nich biezaca, niepelna godzina
LICZBA_SLUPKOW = PELNE_GODZINY + 1
CO_ILE_GODZ_PODPIS = 3
ROZMOWA_MAX_S = 2 * 3600
RE_AGENT = re.compile(r"agent_\d{4}")

WYKONAWCY_KOLEJ = ("subskrypcja", "antigravity", "api")
KOLORY_WYKONAWCOW = {
    "subskrypcja": "#10b981",
    "antigravity": "#3b82f6",
    "api": "#f59e0b",
    "inne": "#64748b",
}
ETYKIETY_WYKONAWCOW = {
    "subskrypcja": "subskrypcja",
    "antigravity": "Antigravity",
    "api": "API",
    "inne": "inne",
}


# ---------- sciezki i zapis atomowy ----------

def plik_html(korzen):
    return Path(korzen) / "_logi" / "stan.html"


def plik_historii(korzen):
    return Path(korzen) / "_logi" / "historia_stanu.jsonl"


def plik_znacznika(korzen):
    return Path(korzen) / "_logi" / "panel_ostatni.json"


def plik_blokady(korzen):
    return Path(korzen) / "_logi" / "panel.lock"


def _zapisz_tekst_atomowo(sciezka, tresc):
    """Zapis atomowy tekstu UTF-8: plik tymczasowy obok i os.replace (z ponowieniem na Windows)."""
    sciezka = Path(sciezka)
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    tmp = sciezka.with_name(f"{sciezka.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(tresc)
    for proba in range(5):
        try:
            os.replace(tmp, sciezka)
            return
        except PermissionError:
            if proba == 4:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.2)


def _wczytaj_json(sciezka):
    try:
        dane = json.loads(Path(sciezka).read_text(encoding="utf-8-sig"))
        return dane if isinstance(dane, dict) else {}
    except (OSError, ValueError):
        return {}


def _czas_na_ts(wartosc):
    if isinstance(wartosc, (int, float)) and not isinstance(wartosc, bool):
        return float(wartosc)
    return okna_pul._czas_na_ts(wartosc)


def _ostatni_ts(korzen):
    """Czas ostatniego wygenerowania stan.html (None, gdy stan.html nie istnieje)."""
    cel = plik_html(korzen)
    if not cel.is_file():
        return None
    zn = _wczytaj_json(plik_znacznika(korzen))
    ts = zn.get("ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    try:
        return cel.stat().st_mtime
    except OSError:
        return None


def _pasy(korzen):
    try:
        return sorted(p for p in Path(korzen).iterdir() if p.is_dir() and RE_AGENT.fullmatch(p.name))
    except OSError:
        return []


def _format_min(sekundy):
    if sekundy is None:
        return "-"
    minuty = max(0, int(sekundy // 60))
    if minuty < 60:
        return f"{minuty} min"
    godz, reszta = divmod(minuty, 60)
    return f"{godz} h {reszta:02d} min"


def _format_za_min(sekundy):
    if sekundy is None:
        return "-"
    minuty = max(1, math.ceil(sekundy / 60))
    if minuty < 60:
        return f"{minuty} min"
    godz, reszta = divmod(minuty, 60)
    return f"{godz} h {reszta:02d} min"


def _format_hhmm(ts):
    if ts is None:
        return "?"
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def _esc(tekst):
    return html.escape("" if tekst is None else str(tekst), quote=True)


def _poczatek_godziny(ts):
    """Poczatek pelnej godziny zegarowej czasu lokalnego, w ktorej lezy ts (np. 05:48:12 -> 05:00:00)."""
    return datetime.fromtimestamp(ts).replace(minute=0, second=0, microsecond=0).timestamp()


def _godziny_osi(teraz):
    """Poczatki godzin na osi 24 h: 24 ostatnie pelne godziny i biezaca, niepelna godzina (ostatnia).

    Kolejne godziny co 3600 s od poczatku biezacej godziny wstecz (przesuniecia strefy w Polsce sa
    pelnogodzinne, wiec granice wypadaja na pelnych godzinach takze przy zmianie czasu).
    """
    biezaca = _poczatek_godziny(teraz)
    return [biezaca - (PELNE_GODZINY - i) * GODZINA_S for i in range(LICZBA_SLUPKOW)]


# ---------- zbieranie danych ----------

def _aktywne_pule_ag(korzen, teraz):
    """Wyczerpane pule Antigravity (gemini, claude) z _logi/pule.json: {nazwa: {do, rodzaj}}."""
    pule = _wczytaj_json(Path(korzen) / "_logi" / "pule.json")
    wynik = {}
    for nazwa in ("gemini", "claude"):
        wpis = pule.get(nazwa)
        if not isinstance(wpis, dict):
            continue
        do_ts = _czas_na_ts(wpis.get("do"))
        if do_ts is not None and teraz < do_ts:
            wynik[nazwa] = {"do": do_ts, "rodzaj": str(wpis.get("rodzaj") or "nieznany")}
    return wynik


def _paczka_ma_done(out, paczka_id):
    return out.is_dir() and any((d / "DONE.json").is_file() for d in out.glob(f"{paczka_id}_*") if d.is_dir())


def _id_z_folderu_wyniku(nazwa):
    return nazwa.rsplit("_", 1)[0] if "_" in nazwa else nazwa


def zbierz_paczki(korzen, teraz, stan_wiader=None):
    """Zwraca (w_toku, czekajace) - listy slownikow bez tresci paczek (tylko pas, id, wykonawca, start)."""
    korzen = Path(korzen)
    stan_w = wiadra.wczytaj_stan(korzen) if stan_wiader is None else stan_wiader
    lokalne = wiadra.paczki_w_toku(korzen, teraz, stan=stan_w)
    czek_zlec = wiadra.czekajace_zlec(korzen, teraz, stan=stan_w)

    w_toku_mapa = {}
    for klucz, info in lokalne.items():
        if "/" not in klucz:
            continue
        pas, pid = klucz.split("/", 1)
        wyk = str(info.get("wykonawca") or "").strip().lower()
        konto = str(info.get("konto") or "").strip()
        etykieta = f"subskrypcja {konto}" if wyk == "subskrypcja" and konto else ETYKIETY_WYKONAWCOW.get(wyk, wyk)
        w_toku_mapa[klucz] = {
            "pas": pas,
            "id": pid,
            "wykonawca": etykieta or "lokalny",
            "klucz_wyk": wyk if wyk in KOLORY_WYKONAWCOW else "inne",
            "start": float(info.get("start") or teraz),
        }

    czekajace_mapa = {}
    for klucz, info in czek_zlec.items():
        if "/" not in klucz or klucz in w_toku_mapa:
            continue
        pas, pid = klucz.split("/", 1)
        od_ts = _czas_na_ts(info.get("od"))
        czekajace_mapa[klucz] = {
            "pas": pas,
            "id": pid,
            "stan": "czeka na miejsce (zlec.py)",
            "od": od_ts if od_ts is not None else teraz,
        }

    for lane in _pasy(korzen):
        inp = lane / "input"
        out = lane / "output"

        # 1. Aktywne rozmowy Antigravity ze znacznika ROZMOWA_TRWA
        if inp.is_dir():
            for znacznik in sorted(inp.glob(f"*/{wiadra.ZNACZNIK_ANTIGRAVITY}")):
                pid = znacznik.parent.name
                klucz = f"{lane.name}/{pid}"
                if klucz in w_toku_mapa or _paczka_ma_done(out, pid):
                    continue
                dane = _wczytaj_json(znacznik)
                start = _czas_na_ts(dane.get("start"))
                if start is None:
                    try:
                        start = znacznik.stat().st_mtime
                    except OSError:
                        continue
                ma_folder = out.is_dir() and any(d.is_dir() for d in out.glob(f"{pid}_*"))
                if not ma_folder and teraz - start >= ROZMOWA_MAX_S:
                    continue
                w_toku_mapa[klucz] = {
                    "pas": lane.name,
                    "id": pid,
                    "wykonawca": "Antigravity",
                    "klucz_wyk": "antigravity",
                    "start": start,
                }
                czekajace_mapa.pop(klucz, None)

        # 2. Foldery w output bez DONE.json (nie ujete wyzej)
        if out.is_dir():
            for d in sorted(out.iterdir()):
                if not d.is_dir() or d.name.startswith("_") or (d / "DONE.json").is_file():
                    continue
                pid = _id_z_folderu_wyniku(d.name)
                klucz = f"{lane.name}/{pid}"
                if klucz in w_toku_mapa:
                    continue
                try:
                    start = d.stat().st_mtime
                except OSError:
                    start = teraz
                w_toku_mapa[klucz] = {
                    "pas": lane.name,
                    "id": pid,
                    "wykonawca": "Antigravity",
                    "klucz_wyk": "antigravity",
                    "start": start,
                }
                czekajace_mapa.pop(klucz, None)

        # 3. Paczki z GOTOWA czekajace na start
        if inp.is_dir():
            for p in sorted(inp.iterdir()):
                if not p.is_dir() or p.name.startswith("_"):
                    continue
                gotowa = p / "GOTOWA"
                if not gotowa.is_file():
                    continue
                klucz = f"{lane.name}/{p.name}"
                if klucz in w_toku_mapa or klucz in czekajace_mapa:
                    continue
                if (p / wiadra.ZNACZNIK_API).is_file():
                    continue
                if out.is_dir() and any(out.glob(f"{p.name}_*")):
                    continue
                try:
                    od_ts = gotowa.stat().st_mtime
                except OSError:
                    od_ts = teraz
                cz = wiadra.czekajacy(p)
                stan_txt = "kolejka (zlec.py pilnuje)" if cz else "kolejka (GOTOWA)"
                czekajace_mapa[klucz] = {
                    "pas": lane.name,
                    "id": p.name,
                    "stan": stan_txt,
                    "od": od_ts,
                }

    w_toku = sorted(w_toku_mapa.values(), key=lambda x: (x["start"], x["pas"], x["id"]))
    czekajace = sorted(czekajace_mapa.values(), key=lambda x: (x["od"], x["pas"], x["id"]))
    return w_toku, czekajace


def _czy_ping(wpis):
    if wpis.get("ping"):
        return True
    if str(wpis.get("typ") or "").strip().lower() == "ping":
        return True
    if str(wpis.get("powod") or "").strip().lower().startswith("ping"):
        return True
    return False


def zbierz_historie_24h(korzen, teraz):
    """Czyta _logi/pula_*.log (wpisy z polem wykonawca, bez pingow) i AUTO.json z ostatnich 24 h.

    Slupki = pelne godziny zegarowe czasu lokalnego (24 ostatnie pelne i biezaca, niepelna jako ostatni),
    wiec granice slupkow nie przesuwaja sie miedzy kolejnymi wygenerowaniami w tej samej godzinie.
    Wszystkie sumy (Razem, na wykonawce, na pas, API, bramki) licza to samo okno co slupki.
    """
    korzen = Path(korzen)
    godziny = _godziny_osi(teraz)
    okno_od = godziny[0]
    okno_do = teraz + 60.0
    slupki = [{"subskrypcja": 0, "antigravity": 0, "api": 0, "inne": 0} for _ in range(LICZBA_SLUPKOW)]
    na_wykonawce = {}
    na_pas = {}
    wydatek_api_24h = 0.0
    paczki_razem = 0

    logi = korzen / "_logi"
    if logi.is_dir():
        for plik in sorted(logi.glob("pula_*.log")):
            pas = plik.stem[len("pula_"):]
            try:
                linie = plik.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            except OSError:
                continue
            for linia in linie:
                linia = linia.strip()
                if not linia:
                    continue
                try:
                    w = json.loads(linia)
                except ValueError:
                    continue
                if not isinstance(w, dict):
                    continue
                wyk_raw = w.get("wykonawca")
                if not isinstance(wyk_raw, str) or not wyk_raw.strip():
                    continue
                if _czy_ping(w) or w.get("limit"):
                    continue
                ts = _czas_na_ts(w.get("czas"))
                if ts is None or ts < okno_od or ts > okno_do:
                    continue
                wyk = wyk_raw.strip().lower()
                kat = wyk if wyk in KOLORY_WYKONAWCOW else "inne"
                paczki = w.get("paczki")
                ile = len(paczki) if isinstance(paczki, list) else 0
                if ile > 0:
                    idx = min(LICZBA_SLUPKOW - 1, max(0, int((ts - okno_od) // GODZINA_S)))
                    slupki[idx][kat] += ile
                    paczki_razem += ile
                    konto = str(w.get("konto") or "").strip()
                    wyk_klucz = f"subskrypcja {konto}" if wyk == "subskrypcja" and konto else ETYKIETY_WYKONAWCOW.get(
                        kat, wyk
                    )
                    na_wykonawce[wyk_klucz] = na_wykonawce.get(wyk_klucz, 0) + ile
                    na_pas[pas] = na_pas.get(pas, 0) + ile
                if wyk == "api":
                    k = w.get("koszt_usd")
                    if isinstance(k, (int, float)) and not isinstance(k, bool):
                        wydatek_api_24h += float(k)

    bramki = {"zielona": 0, "czerwona": 0, "inne": 0}
    for lane in _pasy(korzen):
        out = lane / "output"
        if not out.is_dir():
            continue
        for d in out.iterdir():
            if not d.is_dir() or d.name.startswith("_"):
                continue
            auto_plik = d / "AUTO.json"
            if not auto_plik.is_file():
                continue
            auto = _wczytaj_json(auto_plik)
            if not auto:
                continue
            ts = _czas_na_ts(auto.get("koniec")) or _czas_na_ts(auto.get("start"))
            if ts is None:
                try:
                    ts = auto_plik.stat().st_mtime
                except OSError:
                    continue
            if ts < okno_od or ts > okno_do:
                continue
            status = str(auto.get("bramka") or "").strip().lower()
            if status == "zielona":
                bramki["zielona"] += 1
            elif status == "czerwona":
                bramki["czerwona"] += 1
            elif status and status != "nie_dotyczy":
                bramki["inne"] += 1

    return {
        "okno_od": okno_od,
        "godziny": godziny,
        "slupki": slupki,
        "paczki_razem": paczki_razem,
        "na_wykonawce": sorted(na_wykonawce.items(), key=lambda x: (-x[1], x[0])),
        "na_pas": sorted(na_pas.items(), key=lambda x: (-x[1], x[0])),
        "wydatek_api_24h": round(wydatek_api_24h, 4),
        "bramki": bramki,
    }


def _buduj_probke(stan, teraz):
    ag = stan["wykonawcy"]["antigravity"]
    sub = stan["wykonawcy"]["subskrypcja"]
    api = stan["wykonawcy"]["api"]
    lok = stan["lokalne"]
    ter = stan["termika"]
    pomiar = ter.get("pomiar") if isinstance(ter.get("pomiar"), dict) else {}
    return {
        "ts": round(float(teraz), 3),
        "czas": datetime.fromtimestamp(teraz).isoformat(timespec="seconds"),
        "antigravity": {"w_toku": ag["w_toku"], "pojemnosc": ag["pojemnosc"]},
        "subskrypcja": {"w_toku": sub["w_toku"], "pojemnosc": sub["pojemnosc"]},
        "api": {
            "w_toku": api["w_toku"],
            "pojemnosc": api["pojemnosc"],
            "wydane_usd": api["wydane"],
            "limit_usd": api["limit_usd"],
        },
        "lokalne": {"w_toku": lok["w_toku"], "max": lok["max"], "bramka": bool(lok["bramka"])},
        "temp_c": pomiar.get("temp_c"),
        "cpu_proc": pomiar.get("cpu_proc"),
        "bezpiecznik": bool(ter.get("bezpiecznik")),
    }


def dopisz_historie_stanu(korzen, probka, teraz):
    """Dopisuje probke do _logi/historia_stanu.jsonl, przycina wpisy starsze niz 48 h, zwraca liste probek."""
    plik = plik_historii(korzen)
    granica = teraz - HISTORIA_MAX_S
    wpisy = []
    if plik.is_file():
        try:
            linie = plik.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            linie = []
        for linia in linie:
            linia = linia.strip()
            if not linia:
                continue
            try:
                w = json.loads(linia)
            except ValueError:
                continue
            if not isinstance(w, dict):
                continue
            ts = _czas_na_ts(w.get("ts"))
            if ts is None:
                ts = _czas_na_ts(w.get("czas"))
            if ts is None or ts < granica:
                continue
            w["ts"] = ts
            wpisy.append(w)
    wpisy.append(probka)
    wpisy.sort(key=lambda x: x["ts"])
    tresc = "\n".join(json.dumps(w, ensure_ascii=False, separators=(",", ":")) for w in wpisy) + "\n"
    _zapisz_tekst_atomowo(plik, tresc)
    return wpisy


# ---------- wykresy SVG w linii (bez zewnetrznych zasobow) ----------

KOLEJNOSC_WARSTW = ("subskrypcja", "antigravity", "api", "inne")
TEKST_JASNY = "#ffffff"
TEKST_CIEMNY = "#111827"
LICZBA_FONT_PX = 10.0
LICZBA_MIN_WYS = 12.0   # minimalna wysokosc warstwy (jednostki viewBox), zeby liczba sie zmiescila
LICZBA_SZER_ZNAKU = 6.2  # przyblizona szerokosc cyfry pogrubionej 10 px


def _luminancja(kolor_hex):
    """Wzgledna luminancja koloru #rrggbb wg WCAG 2.x."""
    kolor_hex = kolor_hex.lstrip("#")
    skladowe = []
    for i in (0, 2, 4):
        c = int(kolor_hex[i:i + 2], 16) / 255.0
        skladowe.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = skladowe
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _kontrast(kolor_a, kolor_b):
    la, lb = _luminancja(kolor_a), _luminancja(kolor_b)
    jasny, ciemny = max(la, lb), min(la, lb)
    return (jasny + 0.05) / (ciemny + 0.05)


def _kolor_tekstu_na(kolor_tla):
    """Kolor liczby na warstwie: jasny albo ciemny, ten z wiekszym kontrastem (niezalezny od motywu strony)."""
    if _kontrast(TEKST_JASNY, kolor_tla) >= _kontrast(TEKST_CIEMNY, kolor_tla):
        return TEKST_JASNY
    return TEKST_CIEMNY


def _sumy_24h(hist):
    """Sumy paczek za 24 h na kategorie warstw: {kat: ile} oraz razem."""
    sumy = {kat: 0 for kat in KOLEJNOSC_WARSTW}
    for s in hist["slupki"]:
        for kat in KOLEJNOSC_WARSTW:
            sumy[kat] += s.get(kat, 0)
    return sumy, sum(sumy.values())


def _linia_razem_24h(hist):
    """Jedna linia nad wykresem: „Razem: 61 (subskrypcja 29, Antigravity 27, API 5)”."""
    sumy, razem = _sumy_24h(hist)
    czesci = [f"{ETYKIETY_WYKONAWCOW[k]} {sumy[k]}" for k in WYKONAWCY_KOLEJ]
    if sumy["inne"] > 0:
        czesci.append(f"{ETYKIETY_WYKONAWCOW['inne']} {sumy['inne']}")
    return (
        f'<p class="sum-line chart-total"><strong>Razem: {razem}</strong> ({_esc(", ".join(czesci))})</p>'
    )


def _opis_slupka(godz_od, s):
    """Podpowiedz <title> slupka: „11:00 – subskrypcja 8, Antigravity 2, razem 10”."""
    czesci = [f"{ETYKIETY_WYKONAWCOW[k]} {s.get(k, 0)}" for k in KOLEJNOSC_WARSTW if s.get(k, 0) > 0]
    razem = sum(s.get(k, 0) for k in KOLEJNOSC_WARSTW)
    return f"{godz_od} – {', '.join(czesci)}, razem {razem}"


def _os_czasu(godziny, ml, pw, y):
    """Wspolna os czasu obu wykresow 24 h: kreski i podpisy pelnych godzin co 3 h, „teraz” pod biezaca godzina.

    Kazda godzina (takze biezaca, niepelna) zajmuje szerokosc pw / LICZBA_SLUPKOW. Podpis stoi na granicy
    godziny (poczatek slupka). Granica biezacej godziny nie ma podpisu, zeby nie nachodzil na „teraz”.
    """
    krok_x = pw / float(len(godziny))
    elem = []
    for i, ts in enumerate(godziny[:-1]):
        if datetime.fromtimestamp(ts).hour % CO_ILE_GODZ_PODPIS != 0:
            continue
        x = ml + i * krok_x
        elem.append(f'<text x="{x:.1f}" y="{y}" text-anchor="middle" class="axis">{_format_hhmm(ts)}</text>')
    x_teraz = ml + (len(godziny) - 0.5) * krok_x
    elem.append(f'<text x="{x_teraz:.1f}" y="{y}" text-anchor="middle" class="axis axis-now">teraz</text>')
    return elem


def _svg_slupki_24h(hist, teraz):
    slupki = hist["slupki"]
    godziny = hist.get("godziny") or _godziny_osi(teraz)
    maks = max((sum(s.values()) for s in slupki), default=0)
    maks_y = max(4, maks)
    w, h = 640, 176
    ml, mr, mt, mb = 32, 10, 20, 24
    pw, ph = w - ml - mr, h - mt - mb
    krok_x = pw / float(len(slupki))
    szer_slupka = max(6.0, krok_x * 0.72)
    off_x = (krok_x - szer_slupka) / 2.0

    elem = []
    # linie siatki poziomej
    kroki_y = sorted({0, max(1, maks_y // 2), maks_y})
    for val in kroki_y:
        y = mt + ph - (val / maks_y) * ph
        elem.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w - mr}" y2="{y:.1f}" class="grid"/>')
        elem.append(f'<text x="{ml - 5}" y="{y + 3:.1f}" text-anchor="end" class="axis">{val}</text>')

    # slupki warstwowe wg wykonawcy: liczba w warstwie (gdy sie miesci), suma nad slupkiem, <title> na calym slupku
    for i, s in enumerate(slupki):
        razem = sum(s.get(kat, 0) for kat in KOLEJNOSC_WARSTW)
        if razem <= 0:
            continue
        biezacy = i == len(slupki) - 1
        godz_od = _format_hhmm(godziny[i])
        x = ml + i * krok_x + off_x
        x_srodek = x + szer_slupka / 2.0
        warstwy = []
        liczby = []
        suma_dotad = 0
        for kat in KOLEJNOSC_WARSTW:
            ile = s.get(kat, 0)
            if ile <= 0:
                continue
            y_dol = mt + ph - (suma_dotad / maks_y) * ph
            wys = (ile / maks_y) * ph
            y_gora = y_dol - wys
            kolor = KOLORY_WYKONAWCOW[kat]
            warstwy.append(
                f'<rect x="{x:.1f}" y="{y_gora:.1f}" width="{szer_slupka:.1f}" '
                f'height="{max(1.5, wys):.1f}" rx="2" fill="{kolor}" data-wyk="{kat}" data-ile="{ile}"/>'
            )
            miesci_sie = wys >= LICZBA_MIN_WYS and len(str(ile)) * LICZBA_SZER_ZNAKU + 2 <= szer_slupka
            if miesci_sie:
                y_txt = y_gora + wys / 2.0 + LICZBA_FONT_PX * 0.35
                liczby.append(
                    f'<text x="{x_srodek:.1f}" y="{y_txt:.1f}" text-anchor="middle" class="bar-num" '
                    f'fill="{_kolor_tekstu_na(kolor)}" data-wyk="{kat}">{ile}</text>'
                )
            suma_dotad += ile
        y_sumy = mt + ph - (razem / maks_y) * ph - 4
        klasa = "bar bar-now" if biezacy else "bar"
        opis = _opis_slupka(f"{godz_od} (teraz)" if biezacy else godz_od, s)
        elem.append(
            f'<g class="{klasa}" data-godz="{_esc(godz_od)}"><title>{_esc(opis)}</title>'
            + "".join(warstwy) + "".join(liczby)
            + f'<text x="{x_srodek:.1f}" y="{y_sumy:.1f}" text-anchor="middle" class="bar-sum">{razem}</text></g>'
        )

    # os czasu: pelne godziny co 3 h + „teraz” pod biezaca godzina
    elem.extend(_os_czasu(godziny, ml, pw, h - 6))

    if maks == 0:
        elem.append(
            f'<text x="{ml + pw / 2:.1f}" y="{mt + ph / 2:.1f}" text-anchor="middle" class="empty">'
            f'Brak skończonych paczek w ostatnich 24 h</text>'
        )

    return f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="Paczki na godzinę (24 h)">' + "".join(
        elem
    ) + "</svg>"


def _svg_temperatura_24h(probki, prog_c, teraz):
    godziny = _godziny_osi(teraz)
    okno_od = godziny[0]
    okno_s = len(godziny) * GODZINA_S  # biezaca godzina zajmuje pelna szerokosc, jak slupek
    punkty = []
    for p in probki:
        ts = p.get("ts")
        t = p.get("temp_c")
        if isinstance(ts, (int, float)) and isinstance(t, (int, float)) and not isinstance(t, bool):
            if okno_od <= ts <= teraz + 60.0:
                punkty.append((float(ts), float(t)))

    w, h = 640, 120
    ml, mr, mt, mb = 32, 10, 12, 22
    pw, ph = w - ml - mr, h - mt - mb
    t_min = 35.0
    t_max = max(100.0, float(prog_c) + 8.0)
    if punkty:
        t_min = min(t_min, math.floor(min(t for _, t in punkty) / 5.0) * 5.0)
        t_max = max(t_max, math.ceil(max(t for _, t in punkty) / 5.0) * 5.0)
    zakres = max(10.0, t_max - t_min)

    def map_x(ts):
        ulamek = min(1.0, max(0.0, (ts - okno_od) / okno_s))
        return ml + ulamek * pw

    def map_y(temp):
        ulamek = min(1.0, max(0.0, (temp - t_min) / zakres))
        return mt + ph - ulamek * ph

    elem = []
    for val in (int(t_min), int(round((t_min + t_max) / 2)), int(t_max)):
        y = map_y(val)
        elem.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w - mr}" y2="{y:.1f}" class="grid"/>')
        elem.append(f'<text x="{ml - 5}" y="{y + 3:.1f}" text-anchor="end" class="axis">{val}°</text>')

    # linia progu bezpiecznika
    y_prog = map_y(prog_c)
    elem.append(
        f'<line x1="{ml}" y1="{y_prog:.1f}" x2="{w - mr}" y2="{y_prog:.1f}" class="thresh"/>'
    )
    elem.append(
        f'<text x="{w - mr - 2}" y="{max(mt + 9, y_prog - 3):.1f}" text-anchor="end" class="thresh-lbl">'
        f'próg {prog_c:g} °C</text>'
    )

    if len(punkty) >= 2:
        pts_str = " ".join(f"{map_x(ts):.1f},{map_y(t):.1f}" for ts, t in punkty)
        elem.append(f'<polyline fill="none" class="temp-line" points="{pts_str}"/>')
    if punkty:
        ostatni_ts, ostatni_t = punkty[-1]
        elem.append(
            f'<circle cx="{map_x(ostatni_ts):.1f}" cy="{map_y(ostatni_t):.1f}" r="3.2" class="temp-dot">'
            f'<title>{_format_hhmm(ostatni_ts)}: {ostatni_t:.1f} °C</title></circle>'
        )
    else:
        elem.append(
            f'<text x="{ml + pw / 2:.1f}" y="{mt + ph / 2:.1f}" text-anchor="middle" class="empty">'
            f'Brak próbek temperatury z ostatnich 24 h</text>'
        )

    # ta sama os czasu co na wykresie slupkow
    elem.extend(_os_czasu(godziny, ml, pw, h - 5))

    return f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="Temperatura (24 h)">' + "".join(
        elem
    ) + "</svg>"


# ---------- budowanie HTML ----------

def _pasek_wiadra(etykieta, wartosc_txt, procent, klasa_paska, szczegoly_html, etykieta_stanu=None, klasa_badge="ok"):
    proc = max(0.0, min(100.0, float(procent)))
    badge = f'<span class="badge badge-{klasa_badge}">{_esc(etykieta_stanu)}</span>' if etykieta_stanu else ""
    return (
        '<div class="bucket">'
        f'<div class="bucket-top"><span class="bucket-name">{_esc(etykieta)}{badge}</span>'
        f'<span class="bucket-val">{_esc(wartosc_txt)}</span></div>'
        f'<div class="bar-track"><div class="bar-fill {klasa_paska}" style="width:{proc:.1f}%"></div></div>'
        f'<div class="bucket-meta">{szczegoly_html}</div>'
        '</div>'
    )


def _sekcja_wiader(stan, pule_ag, bramka_cz):
    wyk = stan["wykonawcy"]
    sub = wyk["subskrypcja"]
    ag = wyk["antigravity"]
    api = wyk["api"]
    lok = stan["lokalne"]
    ter = stan["termika"]
    teraz = stan["teraz"]
    karty = []

    # 1. Subskrypcja
    sub_proc = (sub["w_toku"] / sub["pojemnosc"] * 100.0) if sub["pojemnosc"] else 0.0
    sub_stan = "włączona" if sub["wlaczony"] else "wyłączona"
    sub_badge = "ok" if sub["wlaczony"] else "off"
    sub_meta = [f"konto: <strong>{_esc(sub.get('konto') or 'brak')}</strong>", f"stan: {sub_stan}"]
    sub_klasa = "fill-sub"
    if not sub["wlaczony"]:
        sub_klasa = "fill-off"
    elif sub.get("blokada_do"):
        sub_klasa = "fill-err"
        sub_badge = "err"
        sub_stan = "blokada limitu"
        sub_meta.append(f"blokada do <strong>{_format_hhmm(sub['blokada_do'])}</strong>")
    elif sub["w_toku"] >= sub["pojemnosc"]:
        sub_klasa = "fill-warn"
    karty.append(_pasek_wiadra(
        "Subskrypcja", f"{sub['w_toku']} / {sub['pojemnosc']}", sub_proc, sub_klasa,
        " · ".join(sub_meta), sub_stan, sub_badge,
    ))

    # 2. Antigravity
    ag_proc = (ag["w_toku"] / ag["pojemnosc"] * 100.0) if ag["pojemnosc"] else 0.0
    ag_klasa = "fill-ag"
    ag_badge = "ok"
    ag_stan = "aktywne"
    ag_meta = []
    if not ag["wlaczony"]:
        ag_klasa, ag_badge, ag_stan = "fill-off", "off", "wyłączone"
        ag_meta.append("wykonawca wyłączony")
    else:
        if ag["w_toku"] > 0 and ag.get("nastepne_s"):
            ag_meta.append(f"następny żeton za ok. <strong>{_format_za_min(ag['nastepne_s'])}</strong>")
        else:
            ag_meta.append("wszystkie żetony wolne")
        if not ag["puls"]:
            ag_klasa, ag_badge, ag_stan = "fill-err", "err", "brak pulsu"
            ag_meta.append("relay nie odbiera")
        if ag.get("pule_do"):
            ag_klasa, ag_badge, ag_stan = "fill-err", "err", "pule wyczerpane"
            czesci = [f"{k} do {_format_hhmm(v['do'])}" for k, v in sorted(pule_ag.items())]
            opis_pul = ", ".join(czesci) if czesci else f"do {_format_hhmm(ag['pule_do'])}"
            ag_meta.append(f"obie pule wyczerpane ({_esc(opis_pul)})")
        elif pule_ag:
            ag_badge, ag_stan = "warn", "1 pula wyczerpana"
            czesci = [f"pula {k} wyczerpana do {_format_hhmm(v['do'])}" for k, v in sorted(pule_ag.items())]
            ag_meta.append(_esc(", ".join(czesci)))
        else:
            ag_meta.append("pule: aktywne")
        if ag["w_toku"] >= ag["pojemnosc"] and ag_klasa == "fill-ag":
            ag_klasa = "fill-warn"
    karty.append(_pasek_wiadra(
        "Antigravity", f"{ag['w_toku']} / {ag['pojemnosc']} żetonów", ag_proc, ag_klasa,
        " · ".join(ag_meta), ag_stan, ag_badge,
    ))

    # 3. API
    api_proc = (api["w_toku"] / api["pojemnosc"] * 100.0) if api["pojemnosc"] else 0.0
    usd_proc = (api["wydane"] / api["limit_usd"] * 100.0) if api["limit_usd"] > 0 else 100.0
    api_klasa = "fill-api"
    api_badge = "ok"
    api_stan = "włączone"
    if not api["wlaczony"]:
        api_klasa, api_badge, api_stan = "fill-off", "off", "wyłączone"
    elif api["wydane"] >= api["limit_usd"]:
        api_klasa, api_badge, api_stan = "fill-err", "err", "limit USD"
    elif api["w_toku"] >= api["pojemnosc"] or usd_proc >= 80.0:
        api_klasa = "fill-warn"
    api_meta = (
        f"dzisiaj: <strong>{api['wydane']:.2f} / {api['limit_usd']:g} USD</strong> "
        f"({min(100.0, usd_proc):.0f}% limitu)"
    )
    if api.get("powod") and not api["ma_miejsce"] and api["wlaczony"]:
        api_meta += f" · {_esc(api['powod'])}"
    karty.append(_pasek_wiadra(
        "API", f"{api['w_toku']} / {api['pojemnosc']}", api_proc, api_klasa,
        api_meta, api_stan, api_badge,
    ))

    # 4. Praca lokalna
    lok_proc = (lok["w_toku"] / lok["max"] * 100.0) if lok["max"] else 0.0
    lok_klasa = "fill-warn" if lok["w_toku"] >= lok["max"] else "fill-lok"
    lok_badge = "warn" if lok["w_toku"] >= lok["max"] else "ok"
    lok_stan = "pełna" if lok["w_toku"] >= lok["max"] else "wolne miejsce"
    lok_meta = [f"bramka testów: <strong>{'trwa' if lok['bramka'] else 'nie'}</strong>"]
    if bramka_cz is not None:
        lok_meta.append("bramka czeka na miejsce")
    karty.append(_pasek_wiadra(
        "Praca lokalna", f"{lok['w_toku']} / {lok['max']}", lok_proc, lok_klasa,
        " · ".join(lok_meta), lok_stan, lok_badge,
    ))

    # 5. Termika i bezpiecznik
    pomiar = ter.get("pomiar") if isinstance(ter.get("pomiar"), dict) else {}
    temp_c = pomiar.get("temp_c")
    cpu_proc = pomiar.get("cpu_proc")
    prog_c = ter["prog_c"]
    bezp = bool(ter.get("bezpiecznik"))
    if temp_c is None:
        t_val = "brak odczytu"
        t_proc = 0.0
        t_klasa = "fill-off"
    else:
        t_val = f"{temp_c:.0f} °C / próg {prog_c:g} °C"
        t_proc = (temp_c / max(1.0, prog_c)) * 100.0
        t_klasa = "fill-err" if bezp else ("fill-warn" if temp_c >= prog_c - 6 else "fill-ok")
    if not ter.get("wlaczona"):
        t_stan, t_badge = "bezpiecznik wyłączony", "off"
    elif bezp:
        t_stan, t_badge = "BEZPIECZNIK DZIAŁA", "err"
    else:
        t_stan, t_badge = "bezpiecznik OK", "ok"
    t_meta = []
    if cpu_proc is not None:
        t_meta.append(f"CPU: <strong>{cpu_proc}%</strong>")
    if pomiar.get("dlawienie"):
        t_meta.append("<strong>dławienie CPU</strong>")
    if pomiar.get("ts") is not None:
        wiek_s = max(0.0, teraz - float(pomiar["ts"]))
        t_meta.append(f"pomiar sprzed {_format_min(wiek_s)}")
    elif pomiar.get("blad"):
        t_meta.append("błąd odczytu temperatury")
    else:
        t_meta.append("brak pomiaru w pamięci podręcznej")
    karty.append(_pasek_wiadra(
        "Temperatura i bezpiecznik", t_val, t_proc, t_klasa,
        " · ".join(t_meta), t_stan, t_badge,
    ))

    return "\n".join(karty)


def _tabela_w_toku(w_toku, teraz):
    if not w_toku:
        return '<p class="muted">Brak paczek w toku.</p>'
    wiersze = []
    for p in w_toku:
        min_txt = _format_min(max(0.0, teraz - p["start"]))
        kolor = KOLORY_WYKONAWCOW.get(p["klucz_wyk"], KOLORY_WYKONAWCOW["inne"])
        wiersze.append(
            "<tr>"
            f"<td>{_esc(p['pas'])}</td>"
            f"<td><code>{_esc(p['id'])}</code></td>"
            f'<td><span class="dot" style="background:{kolor}"></span>{_esc(p["wykonawca"])}</td>'
            f"<td>{_esc(min_txt)} <span class=\"muted\">({_format_hhmm(p['start'])})</span></td>"
            "</tr>"
        )
    return (
        '<div class="tbl-wrap"><table><thead><tr>'
        '<th>Pas</th><th>Paczka</th><th>Wykonawca</th><th>Od kiedy</th>'
        '</tr></thead><tbody>' + "".join(wiersze) + '</tbody></table></div>'
    )


def _tabela_czekajace(czekajace, teraz):
    if not czekajace:
        return '<p class="muted">Brak paczek czekających.</p>'
    wiersze = []
    for p in czekajace:
        min_txt = _format_min(max(0.0, teraz - p["od"]))
        wiersze.append(
            "<tr>"
            f"<td>{_esc(p['pas'])}</td>"
            f"<td><code>{_esc(p['id'])}</code></td>"
            f"<td>{_esc(p['stan'])}</td>"
            f"<td>{_esc(min_txt)} <span class=\"muted\">({_format_hhmm(p['od'])})</span></td>"
            "</tr>"
        )
    return (
        '<div class="tbl-wrap"><table><thead><tr>'
        '<th>Pas</th><th>Paczka</th><th>Kolejka</th><th>Czeka</th>'
        '</tr></thead><tbody>' + "".join(wiersze) + '</tbody></table></div>'
    )


def _podsumowanie_24h(hist):
    wyk_txt = ", ".join(f"{_esc(k)}: <strong>{v}</strong>" for k, v in hist["na_wykonawce"]) or "brak"
    pas_txt = ", ".join(f"{_esc(k)}: <strong>{v}</strong>" for k, v in hist["na_pas"]) or "brak"
    br = hist["bramki"]
    br_inne = f" (inne: {br['inne']})" if br["inne"] > 0 else ""
    return (
        '<div class="summary-grid">'
        f'<div class="stat"><span class="stat-k">Skończone (24 h)</span>'
        f'<span class="stat-v">{hist["paczki_razem"]}</span></div>'
        f'<div class="stat"><span class="stat-k">Wydatek API (24 h)</span>'
        f'<span class="stat-v">{hist["wydatek_api_24h"]:.2f} USD</span></div>'
        f'<div class="stat"><span class="stat-k">Bramki zielone / czerwone</span>'
        f'<span class="stat-v"><span class="txt-ok">{br["zielona"]}</span> / '
        f'<span class="txt-err">{br["czerwona"]}</span>{_esc(br_inne)}</span></div>'
        '</div>'
        f'<p class="sum-line"><strong>Na wykonawcę:</strong> {wyk_txt}</p>'
        f'<p class="sum-line"><strong>Na pas:</strong> {pas_txt}</p>'
    )


CSS = """
:root {
  --bg: #f6f7f9; --card: #ffffff; --text: #111827; --muted: #6b7280;
  --border: #e5e7eb; --track: #e5e7eb; --grid: #e5e7eb;
  --ok: #10b981; --warn: #f59e0b; --err: #ef4444; --off: #9ca3af;
  --ag: #3b82f6; --sub: #10b981; --api: #f59e0b; --lok: #6366f1;
  --temp: #ef4444; --err-bg: #fef2f2; --err-bd: #fca5a5; --err-tx: #991b1b;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f172a; --card: #1e293b; --text: #f1f5f9; --muted: #94a3b8;
    --border: #334155; --track: #334155; --grid: #334155;
    --err-bg: #450a0a; --err-bd: #dc2626; --err-tx: #fecaca;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 12px; background: var(--bg); color: var(--text);
  font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif;
}
.wrap { max-width: 1120px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
header {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline;
  gap: 6px 12px; padding: 10px 14px; background: var(--card);
  border: 1px solid var(--border); border-radius: 10px;
}
header h1 { margin: 0; font-size: 18px; }
.time { color: var(--muted); font-size: 13px; }
.stale {
  display: none; padding: 10px 14px; border-radius: 10px; font-weight: 600;
  background: var(--err-bg); border: 1px solid var(--err-bd); color: var(--err-tx);
}
.stale.show { display: block; }
.card {
  background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
}
h2 { margin: 0 0 10px; font-size: 15px; }
h3 { margin: 12px 0 6px; font-size: 13px; color: var(--muted); text-transform: uppercase; letter-spacing: .03em; }
.buckets { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px 14px; }
.bucket { display: flex; flex-direction: column; gap: 4px; }
.bucket-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }
.bucket-name { font-weight: 600; display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.bucket-val { font-variant-numeric: tabular-nums; font-weight: 600; font-size: 13px; }
.bucket-meta { color: var(--muted); font-size: 12px; }
.bar-track { height: 9px; background: var(--track); border-radius: 99px; overflow: hidden; }
.bar-fill { height: 100%; border-radius: 99px; }
.fill-sub { background: var(--sub); } .fill-ag { background: var(--ag); }
.fill-api { background: var(--api); } .fill-lok { background: var(--lok); }
.fill-ok { background: var(--ok); } .fill-warn { background: var(--warn); }
.fill-err { background: var(--err); } .fill-off { background: var(--off); }
.badge {
  font-size: 11px; font-weight: 600; padding: 1px 6px; border-radius: 99px;
  border: 1px solid transparent;
}
.badge-ok { color: var(--ok); border-color: var(--ok); }
.badge-warn { color: var(--warn); border-color: var(--warn); }
.badge-err { background: var(--err); color: #ffffff; }
.badge-off { color: var(--muted); border-color: var(--border); }
.tbl-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--border); white-space: nowrap; }
th { color: var(--muted); font-weight: 600; font-size: 12px; }
code { font-family: ui-monospace, Consolas, monospace; font-size: 12px; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; vertical-align: middle; }
.muted { color: var(--muted); margin: 4px 0; font-size: 13px; }
.legend { display: flex; flex-wrap: wrap; gap: 10px; font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.chart { width: 100%; height: auto; display: block; }
.grid { stroke: var(--grid); stroke-width: 1; }
.axis { fill: var(--muted); font-size: 10px; }
.empty { fill: var(--muted); font-size: 12px; }
.bar-num { font-size: 10px; font-weight: 700; font-variant-numeric: tabular-nums; pointer-events: none; }
.bar-sum { fill: var(--text); font-size: 10px; font-weight: 600; font-variant-numeric: tabular-nums; }
.bar-now rect { opacity: .55; }
.axis-now { font-weight: 600; }
.thresh { stroke: var(--err); stroke-width: 1.2; stroke-dasharray: 4 3; }
.thresh-lbl { fill: var(--err); font-size: 10px; font-weight: 600; }
.temp-line { stroke: var(--temp); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.temp-dot { fill: var(--temp); }
.summary-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; margin: 10px 0; }
.stat {
  border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px;
  display: flex; flex-direction: column; gap: 2px;
}
.stat-k { font-size: 11px; color: var(--muted); }
.stat-v { font-size: 16px; font-weight: 700; font-variant-numeric: tabular-nums; }
.txt-ok { color: var(--ok); } .txt-err { color: var(--err); }
.sum-line { margin: 4px 0; font-size: 13px; word-break: break-word; }
@media (max-width: 480px) {
  body { padding: 8px; font-size: 13px; }
  header, .card { padding: 10px; }
  .buckets { grid-template-columns: 1fr; }
}
""".strip()

JS_STALE = """
(function () {
  var banner = document.getElementById("stale-banner");
  var wiekEl = document.getElementById("stale-age");
  if (!banner) return;
  var genMs = Number(banner.getAttribute("data-gen-ms") || "0");
  function sprawdz() {
    if (!genMs) return;
    var roznica = Date.now() - genMs;
    if (roznica > 300000) {
      var min = Math.floor(roznica / 60000);
      if (wiekEl) wiekEl.textContent = String(min);
      banner.classList.add("show");
    } else {
      banner.classList.remove("show");
    }
  }
  sprawdz();
  window.setInterval(sprawdz, 10000);
})();
""".strip()


def zbuduj_html(stan, w_toku, czekajace, hist_24h, probki, pule_ag, bramka_cz=None):
    """Buduje kompletny dokument HTML5 (po polsku, bez zewnetrznych zasobow)."""
    teraz = float(stan["teraz"])
    czas_txt = datetime.fromtimestamp(teraz).strftime("%Y-%m-%d %H:%M:%S")
    gen_ms = int(round(teraz * 1000))
    prog_c = stan["termika"]["prog_c"]

    sumy_24h, _ = _sumy_24h(hist_24h)
    kat_legendy = WYKONAWCY_KOLEJ + (("inne",) if sumy_24h["inne"] > 0 else ())
    legenda = "".join(
        f'<span><span class="dot" style="background:{KOLORY_WYKONAWCOW[k]}"></span>'
        f"{_esc(ETYKIETY_WYKONAWCOW[k])}</span>"
        for k in kat_legendy
    )
    return (
        "<!doctype html>\n"
        '<html lang="pl">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="refresh" content="60">\n'
        "<title>Panel kolejki</title>\n"
        f"<style>\n{CSS}\n</style>\n"
        "</head>\n"
        "<body>\n"
        '<div class="wrap">\n'
        "<header>\n"
        "  <h1>Panel kolejki</h1>\n"
        f'  <span class="time">Odświeżono: <strong>{_esc(czas_txt)}</strong> (co 60 s)</span>\n'
        "</header>\n"
        f'<div id="stale-banner" class="stale" data-gen-ms="{gen_ms}" role="alert">'
        'Uwaga: strona jest starsza niż 5 min (<span id="stale-age">5</span> min temu) — '
        "relay prawdopodobnie nie biegnie.</div>\n"
        '<section class="card">\n'
        "  <h2>Wiadra</h2>\n"
        f'  <div class="buckets">\n{_sekcja_wiader(stan, pule_ag, bramka_cz)}\n  </div>\n'
        "</section>\n"
        '<section class="card">\n'
        f"  <h2>Paczki teraz ({len(w_toku)} w toku, {len(czekajace)} czeka)</h2>\n"
        f"  {_tabela_w_toku(w_toku, teraz)}\n"
        "  <h3>Czekające</h3>\n"
        f"  {_tabela_czekajace(czekajace, teraz)}\n"
        "</section>\n"
        '<section class="card">\n'
        "  <h2>Ostatnie 24 h</h2>\n"
        f"  {_linia_razem_24h(hist_24h)}\n"
        f'  <div class="legend">{legenda}</div>\n'
        f"  {_svg_slupki_24h(hist_24h, teraz)}\n"
        "  <h3>Temperatura (historia 24 h)</h3>\n"
        f"  {_svg_temperatura_24h(probki, prog_c, teraz)}\n"
        f"  {_podsumowanie_24h(hist_24h)}\n"
        "</section>\n"
        "</div>\n"
        f"<script>\n{JS_STALE}\n</script>\n"
        "</body>\n"
        "</html>\n"
    )


# ---------- API generatora i CLI ----------

def zapisz_panel(korzen, teraz=None):
    """Buduje <korzen>/_logi/stan.html (atomowo) i dopisuje probke do <korzen>/_logi/historia_stanu.jsonl."""
    korzen = Path(korzen)
    teraz = time.time() if teraz is None else float(teraz)
    cfg_wyk = wiadra.wczytaj_cfg_wyk(korzen)
    pomiar = wiadra.ostatni_pomiar(korzen)
    stan = wiadra.stan_kolejki(korzen, cfg_wyk=cfg_wyk, teraz=teraz, pomiar=pomiar)
    pule_ag = _aktywne_pule_ag(korzen, teraz)
    bramka_cz = wiadra.bramka_czeka(korzen, teraz)
    w_toku, czekajace = zbierz_paczki(korzen, teraz)
    hist_24h = zbierz_historie_24h(korzen, teraz)
    probka = _buduj_probke(stan, teraz)
    probki = dopisz_historie_stanu(korzen, probka, teraz)
    html_tresc = zbuduj_html(stan, w_toku, czekajace, hist_24h, probki, pule_ag, bramka_cz=bramka_cz)
    cel = plik_html(korzen)
    _zapisz_tekst_atomowo(cel, html_tresc)
    try:
        eksport.zapisz_json(plik_znacznika(korzen), {"ts": teraz, "czas": probka["czas"]})
    except OSError:
        pass
    return cel


def odswiez_jesli_trzeba(korzen, teraz=None, min_odstep_s=ODSTEP_ODSWIEZENIA_S):
    """Wywolywane z relaya: odswieza panel najwyzej raz na min_odstep_s dla calej kolejki (pod blokada)."""
    korzen = Path(korzen)
    teraz = time.time() if teraz is None else float(teraz)
    ostatni = _ostatni_ts(korzen)
    if ostatni is not None and 0 <= teraz - ostatni < min_odstep_s:
        return False
    token = okna_pul._zajmij_blokade(plik_blokady(korzen), BLOKADA_MAX_S, czekaj_s=0.0)
    if token is None:
        return False
    try:
        ostatni = _ostatni_ts(korzen)
        if ostatni is not None and 0 <= teraz - ostatni < min_odstep_s:
            return False
        zapisz_panel(korzen, teraz=teraz)
        return True
    finally:
        okna_pul._zwolnij_blokade(plik_blokady(korzen), token)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generuje panel kolejki (_logi/stan.html)")
    ap.add_argument("--korzen", default=None, help="katalog kolejki (domyslnie KORZEN)")
    a = ap.parse_args(argv)
    cel = zapisz_panel(Path(a.korzen) if a.korzen else KORZEN)
    eksport.wypisz(str(cel))
    return 0


if __name__ == "__main__":
    sys.exit(main())
