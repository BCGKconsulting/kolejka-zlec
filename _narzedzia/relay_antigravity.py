"""Relay po stronie Antigravity (sidecar typu schedule, co 5 min): gdy w _gemini_lane/<agent>/input sa gotowe
paczki, buduje dla kazdej kopie robocza (prace/<ID>/repo) i zaczyna rozmowy w projekcie tego agenta przez
`agentapi new-conversation` (najwyzej `rownolegle` rozmow naraz, pole pasa w pasy.json, domyslnie 1).

Uruchamia go WYLACZNIE aplikacja Antigravity (sidecar; `agentapi` jest w PATH tylko w procesie sidecar).
Inne skrypty i agenci tego pliku nie uruchamiaja (warunki korzystania z Antigravity, patrz README).

Uzycie (w sidecar.json): pythonw.exe -I relay_antigravity.py --agent agent_0001 [--dry-run] [--pasy <pasy.json>]
Kody: 0 ok (takze: nic do zrobienia, brak wolnych miejsc), 2 zle wywolanie albo zla konfiguracja pasa,
3 brak agentapi, 4 agentapi zwrocil blad.
Log: _gemini_lane/_logi/relay_<agent>.log (tylko zdarzenia, bez wpisu co 5 min, gdy nic sie nie dzieje).
Odstep startow: miedzy wyzwoleniami kolejnych rozmow (z dowolnego pasa) mija co najmniej ODSTEP_STARTOW_S;
wspolny znacznik w _logi/ostatni_start.json (okna_pul.zarezerwuj_start). Gdy odstep nie minal, paczka zostaje
w kolejce do nastepnego biegu.
Wiadro Antigravity: kazde wyzwolenie rozmowy zuzywa zeton (wiadra.pobierz_zeton); brak zetonu =
paczka zostaje w kolejce do nastepnego biegu (jedna linia w logu). Pingi pul nie zuzywaja zetonow.
Dyspozytor: paczke z GOTOWA bez zywego zlec.py/czekaj.py
(znacznik CZEKAJACY) relay przekazuje wedlug wiader i kolejnosci jak zlec.py; wykonawce lokalnego (subskrypcja, api)
uruchamia jako odlaczony proces `pythonw -I wykonawcy.py --wykonaj <pas> <ID> --wykonawca <nazwa>` i nie czeka.
Wynik `limit` przy obu wyczerpanych pulach tylko, gdy nikt nie bedzie dostepny w ciagu max_czekanie_min; paczka
z wynikiem `limit` wraca do kolejki, gdy ktos ma miejsce (raz na reset puli).
"""
import argparse, json, os, re, shutil, subprocess, sys, time
from datetime import datetime, timedelta
from pathlib import Path

# -I wylacza katalog skryptu ze sciezki importu, a potrzebujemy eksport.py (wspolna budowa migawki)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ustawienia  # noqa: E402
import eksport  # noqa: E402
import okna_pul  # noqa: E402
import panel  # noqa: E402
import pauza  # noqa: E402
import wiadra  # noqa: E402

KORZEN = ustawienia.KORZEN
PROMPT = ustawienia.KOD / "prompt_antigravity.md"
PASY = None                    # None: <KORZEN>/_narzedzia/pasy.json (testy podmieniaja KORZEN albo PASY)
PONOW_PO_S = 2 * 3600          # ta sama paczka nie jest wyzwalana ponownie wczesniej niz po 2 h
START_S = 15 * 60              # swieza rozmowa bez folderu w output\ tez zajmuje miejsce (model jeszcze czyta)
AUTO_TRWA_MAX_S = 90 * 60      # swiezy znacznik AUTO_trwa chroni przed podwojnym startem odbior_auto.py
POSTOJ_S = 10 * 60             # rozmowa bez zmian w .db (albo bez .db od startu) przez 10 min = stoi
PONOW_PULE_S = 30 * 60         # gdy czas resetu limitu jest nieznany, kolejka sprawdzi pule po 30 min
CZEKAJ_NA_MODULY_S = 30 * 60   # pas z testami: tyle czeka start paczki na moduly (node_modules), potem start bez testow
PING_BEZCZYNNOSC_S = okna_pul.PING_BEZCZYNNOSC_S  # podtrzymanie (reset poza harmonogramem): ping po 12 h bez rozmowy
# odstep miedzy startami rozmow: wartosc zyje w okna_pul (wspolna z pingami); zmiana tylko tam
ODSTEP_STARTOW_S = okna_pul.ODSTEP_STARTOW_S
ZASTEPCZY = {
    "gemini": "claude-sonnet-5-5-high",
    "claude": "gemini-4-neon-high",
}
ZNACZNIK_API = "WYKONAWCA_API"
ZNACZNIK_ANTIGRAVITY = "ROZMOWA_TRWA"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
# sygnatury komunikatow limitu Antigravity (UI, CLI, API); gole "quota" dawalo
# falszywe trafienia w rozmowach, ktore pisza o limitach
RE_LIMIT = re.compile(
    rb"RESOURCE_EXHAUSTED|quota reached|quota limit for this model|exhausted your capacity|"
    rb"baseline quota will refresh|quota will reset|Individual quota|Resource has been exhausted", re.I)
RE_RESET_GO = re.compile(r"(?:resets? (?:in|after))\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)(?:\.\d+)?s)?", re.I)
RE_RESET_US = re.compile(
    r"(?:refresh on|resume using this model at|resets? (?:on|at))\s+(\d{1,2})/(\d{1,2})/(\d{4}),?\s+"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AP]M)?", re.I)
GRANICA_5H_S = 5 * 3600 + 15 * 60     # reset blizej niz 5 h 15 min = limit 5-godzinny, dalej = tygodniowy
RE_RODZAJ_5H = re.compile(r"\b(?:5-hour|five hour|5 hour|5h)\b", re.I)
RE_RESET_HM = re.compile(r"\bin\s+(\d+)\s+hours?(?:\s*(?:,|and)?\s*(\d+)\s+minutes?)?\b", re.I)
RE_RESET_M = re.compile(r"\bin\s+(\d+)\s+minutes?\b", re.I)
RE_RESET_ISO = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\b"
)


def log(agent, tekst, korzen=None):
    """Wpis w <korzen>/_logi/relay_<agent>.log; funkcje, ktore znaja pas, podaja korzen=lane.parent."""
    linia = f"{datetime.now().isoformat(timespec='seconds')} [{agent}] {tekst}".replace("\n", " | ")
    logi = Path(KORZEN if korzen is None else korzen) / "_logi"
    try:
        logi.mkdir(parents=True, exist_ok=True)
        with open(logi / f"relay_{agent}.log", "a", encoding="utf-8") as f:
            f.write(linia + "\n")
    except OSError:
        pass
    try:
        if sys.stdout is not None:
            print(linia, flush=True)
    except Exception:
        pass


def dziennik(agent):
    """Log w formacie funkcji eksport.py: log(tekst, poziom)."""
    return lambda tekst, poziom="INFO": log(agent, tekst if poziom == "INFO" else f"{poziom}: {tekst}")


def gotowe(lane):
    inp, out = lane / "input", lane / "output"
    if not inp.is_dir():
        return []
    wynik = []
    for p in inp.iterdir():
        if p.is_dir() and not p.name.startswith("_") and (p / "GOTOWA").is_file():
            if (p / ZNACZNIK_API).is_file():
                continue
            if not (out.is_dir() and any(out.glob(p.name + "_*"))):
                wynik.append(((p / "GOTOWA").stat().st_mtime_ns, p.name))
    return [n for _, n in sorted(wynik)]    # od najstarszej, jak w INSTRUKCJA.md


# pole „- **Model:** …” w PACZKA.md -> identyfikator modelu agentapi (identyfikatory z language_server.exe)
MODELE = {
    "neon-low": "gemini-4-neon-low", "neon-medium": "gemini-4-neon-medium",
    "neon-high": "gemini-4-neon-high", "neon-xhigh": "gemini-4-neon-xhigh",
    "opus-medium": "claude-opus-5-5-medium", "opus-high": "claude-opus-5-5-high", "opus-max": "claude-opus-5-5-max",
    # goly "claude-sonnet-5-5" daje fallback na inny model; wybieralne ID maja przyrostek
    "sonnet": "claude-sonnet-5-5-high", "sonnet-high": "claude-sonnet-5-5-high",
    "sonnet-medium": "claude-sonnet-5-5-medium", "sonnet-max": "claude-sonnet-5-5-max",
}
RE_MODEL = re.compile(r"\*\*Model:\*\*\s*`?(?:gemini-4-)?([a-z]+(?:-[a-z]+)?)", re.I)


def rozwiaz_model(wartosc, domyslny):
    """Zamienia krotka nazwe z pola Model lub model_domyslny (albo pelne ID) na ID modelu agentapi."""
    if not wartosc or not isinstance(wartosc, str):
        return domyslny
    klucz_m = wartosc.strip().lower()
    if klucz_m.startswith("gemini-4-"):
        klucz_m = klucz_m[len("gemini-4-"):]
    if klucz_m in MODELE:
        return MODELE[klucz_m]
    if wartosc.strip() in MODELE.values():
        return wartosc.strip()
    return domyslny


def _scal_model_domyslny(globalny, pas=None):
    """Scala globalne model_domyslny z opcjonalnym nadpisaniem w pasie (klucze po typie paczki)."""
    wynik = {}
    for zrodlo_md in (globalny, pas.get("model_domyslny") if isinstance(pas, dict) else None):
        if isinstance(zrodlo_md, dict):
            for k, v in zrodlo_md.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    wynik[k.strip().lower()] = v.strip()
    return wynik


def model_domyslny_typu(typ, domyslny, pas=None, globalny=None):
    """Domyslny model dla typu paczki (nadpisanie w pasie > globalne model_domyslny > domyslny)."""
    mapa = _scal_model_domyslny(globalny, pas)
    wartosc = mapa.get(str(typ or "").strip().lower())
    return rozwiaz_model(wartosc, domyslny) if wartosc else domyslny


def model_paczki(lane, paczka, domyslny):
    """Model jednej paczki z pola „Model:”; brak pola albo nieznana wartosc: domyslny."""
    try:
        m = RE_MODEL.search((lane / "input" / paczka / "PACZKA.md").read_text(encoding="utf-8"))
    except OSError:
        m = None
    return MODELE.get(m.group(1).lower(), domyslny) if m else domyslny


def pole(tekst, nazwa):
    """Wartosc pola „- **<nazwa>:** wartosc” z PACZKA.md (pierwsze slowo). Brak pola, puste albo opis
    zamiast wartosci (np. „—”, „(opcjonalnie)”): None."""
    m = re.search(rf"^[ \t]*[-*]?[ \t]*\*\*{nazwa}(?::\*\*|\*\*:)[ \t]*`?([^\s`]*)", tekst, re.M | re.I)
    if not m:
        return None
    w = m.group(1).rstrip(".,;")
    return w if re.match(r"[A-Za-z0-9]", w) else None


RE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")


def rozwiaz_commit(zrodlo, wartosc):
    """(hash, None) albo (None, przyczyna odmowy). Dozwolone: hash commita (pelny lub skrocony) albo znacznik.
    Nazwa galezi jest zabroniona, bo jest ruchoma."""
    if not RE_REF.fullmatch(wartosc) or ".." in wartosc:
        return None, f"niedozwolona wartosc {wartosc!r} (podaj hash commita albo znacznik)"

    def rev(ref):
        r = eksport.git("-C", zrodlo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None

    h = rev(f"refs/tags/{wartosc}")
    if h:
        return h, None
    if re.fullmatch(r"[0-9a-fA-F]{4,40}", wartosc):
        h = rev(wartosc)
        if h and h.startswith(wartosc.lower()):
            return h, None
    if eksport.git("-C", zrodlo, "show-ref", "--verify", "-q", f"refs/heads/{wartosc}").returncode == 0:
        return None, f"{wartosc!r} to nazwa galezi (ruchoma); podaj hash commita albo znacznik"
    return None, (f"{wartosc!r} nie jest commitem ani znacznikiem w repo zrodlowym pasa "
                  f"(albo skrot hasha jest niejednoznaczny)")


def opis_paczki(lane, paczka, domyslny, pas, model_domyslny=None):
    """{"model", "typ", "baza", "porownaj", "baza_z", "repo", "siec"}; {"odmowa": przyczyna} (blad paczki,
    relay zapisuje wynik `blokada`) albo {"blad": opis} (blad po naszej stronie, np. repo zrodlowe; paczka czeka)."""
    if not RE_ID.fullmatch(paczka):
        return {"odmowa": f"niedozwolone ID paczki {paczka!r} (tylko litery, cyfry i myslniki)"}
    try:
        tekst = (lane / "input" / paczka / "PACZKA.md").read_text(encoding="utf-8")
    except OSError:
        tekst = ""
    zrodlo = pas.get("zrodlo")
    if not zrodlo:
        typ = (pole(tekst, "Typ") or "dokument").lower()
        if typ not in ("dokument", "recenzja"):
            return {"odmowa": f"pas bez repozytorium: Typ {typ!r} niedozwolony (dozwolone: dokument, recenzja)"}
        repo = False
    else:
        typ = (pole(tekst, "Typ") or "kod").lower()
        if typ not in ("kod", "recenzja", "dokument"):
            return {"odmowa": f"nieznany Typ: {typ!r} (dozwolone: kod, recenzja, dokument)"}
        repo = typ != "dokument"

    # pole Siec (takze z polskim znakiem): domyslnie nie; tak tylko dla paczek bez kopii repozytorium
    siec_w = pole(tekst, "Sie[cć]")
    if siec_w is None:
        siec = False
    elif siec_w.lower() in ("tak", "nie"):
        siec = siec_w.lower() == "tak"
    else:
        return {"odmowa": f"nieznana wartosc pola Siec: {siec_w!r} (dozwolone: tak, nie)"}
    if siec and repo:
        return {"odmowa": "Siec: tak tylko dla paczek bez repozytorium (Typ dokument); research zlec osobna paczka"}

    domyslny_typu = model_domyslny_typu(typ, domyslny, pas=pas, globalny=model_domyslny)

    if not repo:
        for nazwa in ("Baza", "Por[oó]wnaj"):
            if pole(tekst, nazwa):
                powod = "pas bez repozytorium" if not zrodlo else "paczka Typ dokument"
                return {"odmowa": f"{powod}: pola Baza i Porownaj sa niedozwolone"}
        return {"model": model_paczki(lane, paczka, domyslny_typu), "typ": typ, "baza": None, "porownaj": None,
                "baza_z": "bez repozytorium", "repo": False, "siec": siec}

    wartosc = pole(tekst, "Baza")
    if wartosc:
        baza, blad = rozwiaz_commit(zrodlo, wartosc)
        if blad:
            return {"odmowa": f"pole Baza: {blad}"}
        baza_z = f"Baza: {wartosc}"
    else:
        r = eksport.git("-C", zrodlo, "rev-parse", "--verify", "-q", f"{pas['galaz']}^{{commit}}")
        if r.returncode != 0 or not r.stdout.strip():
            return {"blad": f"nie odczytano czubka {pas['galaz']} w {zrodlo}: {(r.stderr or '').strip()[:200]}"}
        baza, baza_z = r.stdout.strip(), f"czubek {pas['galaz']}"
    porownaj = None
    wartosc = pole(tekst, "Por[oó]wnaj")
    if wartosc:
        porownaj, blad = rozwiaz_commit(zrodlo, wartosc)
        if blad:
            return {"odmowa": f"pole Porownaj: {blad}"}
    return {"model": model_paczki(lane, paczka, domyslny_typu), "typ": typ, "baza": baza, "porownaj": porownaj,
            "baza_z": baza_z, "repo": True, "siec": False}


def klucz(op):
    """Paczki w jednej rozmowie: ten sam model, baza, Porownaj, typ i siec."""
    return op["model"], op["baza"], op["porownaj"], op["typ"], bool(op.get("siec", False))


def odmow(agent, lane, paczka, przyczyna):
    """Wynik `blokada` bez rozmowy: odbior.py powiadomi agenta pasma jak przy zwyklym wyniku."""
    teraz = datetime.now()
    d = lane / "output" / f"{paczka}_{teraz:%Y-%m-%d}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "RAPORT.md").write_text(
        f"# Paczka {paczka}: odmowa relaya\n\n"
        f"Relay nie zaczal rozmowy dla tej paczki.\n\n"
        f"Przyczyna: {przyczyna}\n\n"
        f"Po poprawce w PACZKA.md usun albo zarchiwizuj ten folder wyniku (relay bierze tylko paczki "
        f"bez folderu w output) albo zloz paczke z nowym ID, np. {paczka}-b.\n", encoding="utf-8")
    eksport.zapisz_json(d / "DONE.json", {
        "id": paczka, "status": "blokada", "podsumowanie": f"Relay odmowil: {przyczyna}"[:300],
        "model": "relay", "baza": None, "start": teraz.isoformat(timespec="seconds"),
        "koniec": datetime.now().isoformat(timespec="seconds")})
    log(agent, f"{paczka}: odmowa ({przyczyna}); zapisano {d.name}/DONE.json ze statusem blokada")


def pula_modelu(model):
    """Pula modelu w Antigravity: 'claude' dla modeli claude-*, w przeciwnym razie 'gemini'."""
    return "claude" if str(model or "").lower().startswith("claude-") else "gemini"


def _czas_na_ts(wartosc):
    """Znacznik ISO (lokalny albo ze strefa/Z) -> timestamp (float) albo None."""
    if not wartosc or not isinstance(wartosc, str):
        return None
    try:
        s = wartosc.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, OSError):
        return None


def _dekoduj_probke(surowy):
    """Dekoduje surowe bajty na tekst z zastapieniem znakow niedrukowalnych."""
    tekst = surowy.decode("utf-8", errors="replace")
    oczyszczony = "".join(c if (c.isprintable() and c != "\ufffd") else " " for c in tekst)
    return re.sub(r"\s+", " ", oczyszczony).strip()


def _parsuj_reset(probka, mtime):
    """Wyciaga czas resetu limitu (ISO) z probki bledu albo zwraca None."""
    m = RE_RESET_GO.search(probka)
    if m and any(m.groups()):
        sek = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)
        return (datetime.fromtimestamp(mtime) + timedelta(seconds=sek)).isoformat(timespec="seconds")
    m = RE_RESET_US.search(probka)
    if m:
        mies, dzien, rok, godz, minuta = (int(m.group(i)) for i in range(1, 6))
        sek = int(m.group(6) or 0)
        ampm = (m.group(7) or "").upper()
        if ampm == "PM" and godz < 12:
            godz += 12
        if ampm == "AM" and godz == 12:
            godz = 0
        try:
            return datetime(rok, mies, dzien, godz, minuta, sek).isoformat(timespec="seconds")
        except ValueError:
            pass
    m = RE_RESET_HM.search(probka)
    if m:
        godz = int(m.group(1))
        minuty = int(m.group(2) or 0)
        return (datetime.fromtimestamp(mtime) + timedelta(hours=godz, minutes=minuty)).isoformat(
            timespec="seconds"
        )
    m = RE_RESET_M.search(probka)
    if m:
        minuty = int(m.group(1))
        return (datetime.fromtimestamp(mtime) + timedelta(minutes=minuty)).isoformat(timespec="seconds")
    ostatni = None
    for m in RE_RESET_ISO.finditer(probka):
        kand = m.group(1)
        ts = _czas_na_ts(kand)
        if ts is None:
            continue
        if ts > mtime:
            return kand
        ostatni = kand
    return ostatni


def rozpoznaj_limit(plik, model=None, mtime=None):
    """Przeszukuje surowe bajty pliku <conv>.db (tylko odczyt) pod katem limitu puli.
    Zwraca {pula, rodzaj, reset, probka} albo None, gdy brak trafienia."""
    plik = Path(plik)
    try:
        if mtime is None:
            mtime = plik.stat().st_mtime
        dane = plik.read_bytes()
    except OSError:
        return None
    ostatnie = None
    for m in RE_LIMIT.finditer(dane):
        ostatnie = m
    if ostatnie is None:
        return None
    start = max(0, ostatnie.start() - 200)
    koniec = min(len(dane), ostatnie.end() + 200)
    probka = _dekoduj_probke(dane[start:koniec])
    reset = _parsuj_reset(probka, mtime)
    reset_ts = _czas_na_ts(reset)
    if reset_ts is not None and reset_ts > mtime:
        # komunikaty nie roznia limitu 5 h od tygodniowego; rozstrzyga odleglosc resetu
        rodzaj = "5h" if reset_ts - mtime <= GRANICA_5H_S else "tydzien"
    elif RE_RODZAJ_5H.search(probka):
        rodzaj = "5h"
    elif "week" in probka.lower():
        rodzaj = "tydzien"
    else:
        rodzaj = "nieznany"
    return {
        "pula": pula_modelu(model),
        "rodzaj": rodzaj,
        "reset": reset,
        "probka": probka,
    }


def plik_pul():
    return KORZEN / "_logi" / "pule.json"


def wczytaj_pule():
    """Wczytuje wspolny stan pul z <KORZEN>/_logi/pule.json; blad odczytu daje {}."""
    try:
        dane = json.loads(plik_pul().read_text(encoding="utf-8-sig"))
        return dane if isinstance(dane, dict) else {}
    except (OSError, ValueError):
        return {}


def zapisz_pule(pule, agent=None):
    """Zapis atomowy <KORZEN>/_logi/pule.json; blad zapisu nie zatrzymuje kolejki."""
    try:
        plik = plik_pul()
        plik.parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik, pule)
        return True
    except OSError as e:
        if agent:
            log(agent, f"nie zapisano pule.json: {e}")
        return False


def pula_wyczerpana(pule, nazwa, teraz=None):
    """Zwraca wpis puli, gdy teraz < do; w przeciwnym razie None."""
    teraz = time.time() if teraz is None else teraz
    wpis = pule.get(nazwa) if isinstance(pule, dict) else None
    if not isinstance(wpis, dict):
        return None
    do_ts = _czas_na_ts(wpis.get("do"))
    if do_ts is not None and teraz < do_ts:
        return wpis
    return None


def _paczka_ma_done(out, paczka):
    return out.is_dir() and any((d / "DONE.json").is_file() for d in out.glob(paczka + "_*") if d.is_dir())


def _przenies_do_limitu(out, paczka, teraz, dane_limitu):
    """Przenosi foldery wyniku paczki bez DONE.json do output/_limit/<ID>_<data>_<HHMMSS>/ i zapisuje LIMIT.json."""
    if not out.is_dir():
        return
    hms = datetime.fromtimestamp(teraz).strftime("%H%M%S")
    kat_limit = out / "_limit"
    for d in sorted(p for p in out.glob(paczka + "_*") if p.is_dir() and not (p / "DONE.json").is_file()):
        kat_limit.mkdir(parents=True, exist_ok=True)
        cel = kat_limit / f"{d.name}_{hms}"
        nr = 1
        while cel.exists():
            cel = kat_limit / f"{d.name}_{hms}_{nr}"
            nr += 1
        shutil.move(str(d), str(cel))
        eksport.zapisz_json(cel / "LIMIT.json", dane_limitu)


def sprawdz_postoje(agent, lane, stan, teraz=None):
    """Wykrywa stojace rozmowy i przelacza paczki po wykryciu limitu puli; zwraca True przy zmianie stanu."""
    teraz = time.time() if teraz is None else teraz
    rozmowy = stan.get("_rozmowy")
    if not isinstance(rozmowy, dict):
        return False
    out = lane / "output"
    zmieniono = False
    for conv, info in rozmowy.items():
        if not isinstance(info, dict) or info.get("limit"):
            continue
        paczki = list(info.get("paczki") or [])
        niedokonczone = [p for p in paczki if not _paczka_ma_done(out, p)]
        if not niedokonczone:
            continue
        plik = ROZMOWY_DB / f"{conv}.db"
        if plik.is_file():
            try:
                mtime = plik.stat().st_mtime
            except OSError:
                continue
            wiek = teraz - mtime
            if wiek < POSTOJ_S:
                if info.pop("postoj_zalogowany", None):
                    zmieniono = True
                continue
            limit = rozpoznaj_limit(plik, model=info.get("model"), mtime=mtime)
        else:
            wiek = teraz - info.get("start", 0)
            if wiek <= POSTOJ_S:
                continue
            limit = None
        z_puli = False
        if limit is None:
            # postoj bez sladu limitu, gdy pula rozmowy jest juz wyczerpana w pule.json = limit
            pula_r = pula_modelu(info.get("model"))
            wpis_puli = pula_wyczerpana(wczytaj_pule(), pula_r, teraz)
            if wpis_puli:
                limit = {"pula": pula_r, "rodzaj": wpis_puli.get("rodzaj") or "nieznany",
                         "reset": wpis_puli.get("reset"),
                         "probka": f"postoj {int(wiek // 60)} min bez sladu limitu; pula {pula_r} wyczerpana "
                                   f"w pule.json do {wpis_puli.get('do')}"}
                z_puli = True
        if limit is None:
            if not info.get("postoj_zalogowany"):
                log(agent, f"rozmowa {conv} stoi od {int(wiek // 60)} min, bez sladu limitu")
                info["postoj_zalogowany"] = True
                zmieniono = True
            continue
        pula = limit["pula"]
        reset = limit["reset"]
        if z_puli:
            log(agent, f"rozmowa {conv} stoi od {int(wiek // 60)} min bez sladu limitu, a pula {pula} jest "
                       f"wyczerpana w pule.json: traktuje jak przerwana limitem")
        else:
            do_iso = reset or (datetime.fromtimestamp(teraz) + timedelta(seconds=PONOW_PULE_S)).isoformat(
                timespec="seconds"
            )
            pule = wczytaj_pule()
            pule[pula] = {
                "wyczerpana": datetime.fromtimestamp(teraz).isoformat(timespec="seconds"),
                "rodzaj": limit["rodzaj"],
                "reset": reset,
                "do": do_iso,
                "probka": limit["probka"],
                "pas": agent,
                "rozmowa": conv,
            }
            zapisz_pule(pule, agent=agent)
        dane_limitu = {
            "pula": pula,
            "rodzaj": limit["rodzaj"],
            "reset": reset,
            "probka": limit["probka"],
            "rozmowa": conv,
        }
        for p in niedokonczone:
            try:
                _przenies_do_limitu(out, p, teraz, dane_limitu)
            except OSError as e:
                log(agent, f"{p}: nie przeniesiono folderu do output/_limit: {e}")
            try:
                (lane / "input" / p / ZNACZNIK_ANTIGRAVITY).unlink()
            except OSError:
                pass
            stan.pop(p, None)
        info["limit"] = True
        zmieniono = True
        reset_txt = reset or "nieznany"
        log(agent, f"limit puli {pula} ({limit['rodzaj']}, reset {reset_txt}) w rozmowie {conv}; "
                   f"paczki {', '.join(niedokonczone)} wracaja do kolejki")
    return zmieniono


def _opis_rodzaju_raport(rodzaj):
    return {"5h": "5-godzinny", "tydzien": "tygodniowy"}.get(rodzaj, "nieznany")


def _skrot_puli(wpis):
    return {
        "rodzaj": wpis.get("rodzaj", "nieznany"),
        "reset": wpis.get("reset"),
        "do": wpis.get("do"),
    }


def zapisz_limit(agent, lane, paczka, wycz_gemini, wycz_claude):
    """Wynik `limit` bez rozmowy, gdy obie pule modeli w Antigravity sa wyczerpane."""
    teraz = datetime.now()
    d = lane / "output" / f"{paczka}_{teraz:%Y-%m-%d}"
    d.mkdir(parents=True, exist_ok=True)
    limit_dane = {"gemini": _skrot_puli(wycz_gemini), "claude": _skrot_puli(wycz_claude)}

    def linia_puli(etykieta, wpis):
        rodzaj = _opis_rodzaju_raport(wpis.get("rodzaj"))
        if wpis.get("reset"):
            reset = wpis["reset"]
        else:
            reset = f"nieznany; kolejka sprawdzi ponownie o {wpis.get('do') or '?'}"
        return f"- **{etykieta}:** limit {rodzaj}, reset: {reset}"

    (d / "RAPORT.md").write_text(
        f"# Paczka {paczka}: wyczerpane limity Antigravity\n\n"
        f"Obie pule modeli w Antigravity są wyczerpane:\n\n"
        f"{linia_puli('Pula Gemini', limit_dane['gemini'])}\n"
        f"{linia_puli('Pula Claude', limit_dane['claude'])}\n\n"
        f"Paczka nie została wykonana. Zleć ją ponownie przez zlec.py pod nowym ID (inny wykonawca albo po resecie) "
        f"albo zrób ją sama we własnej sesji.\n",
        encoding="utf-8",
    )
    eksport.zapisz_json(d / "DONE.json", {
        "id": paczka,
        "status": "limit",
        "podsumowanie": "Obie pule Antigravity wyczerpane (Gemini i Claude); paczka niewykonana.",
        "model": "relay",
        "baza": None,
        "limit": limit_dane,
        "start": teraz.isoformat(timespec="seconds"),
        "koniec": datetime.now().isoformat(timespec="seconds"),
    })
    log(agent, f"{paczka}: obie pule wyczerpane; zapisano {d.name}/DONE.json ze statusem limit")


# ---------- dyspozytor: paczki bez czekajacego agenta ----------

LOKALNI = ("subskrypcja", "api")


def _pythonw():
    exe = Path(sys.executable)
    return str(exe.parent / "pythonw.exe") if (exe.parent / "pythonw.exe").is_file() else str(exe)


def _uruchom_wykonawce_systemowo(cmd):
    """Proces odlaczony, bez okna (jak eksport.uruchom_w_tle), ale zwraca PID: rezerwacja miejsca w wiadrach
    przechodzi na ten proces. Blad startu: None."""
    flagi = NO_WINDOW | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        try:
            return subprocess.Popen(cmd, creationflags=flagi | 0x01000000, **kw).pid   # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            return subprocess.Popen(cmd, creationflags=flagi, **kw).pid
    except OSError:
        return None


URUCHOM_WYKONAWCE = _uruchom_wykonawce_systemowo     # testy podmieniaja (atrapa procesu)


def polecenie_wykonawcy(agent, paczka, nazwa, korzen, pasy_sciezka):
    return [_pythonw(), "-I", str(Path(__file__).with_name("wykonawcy.py")), "--wykonaj", agent, paczka,
            "--wykonawca", nazwa, "--korzen", str(korzen), "--pasy", str(pasy_sciezka)]


def _lokalna_api(pas, cfg_wyk):
    import wykonawcy
    return wykonawcy.czy_terminal({"repo": bool(pas.get("zrodlo"))}, cfg_wyk.get("api") or {})


def rozdziel_paczki(agent, lane, pas, pasy_sciezka, kandydaci, teraz, dry_run=False, model=None):
    """Dyspozytor: paczki z GOTOWA, ktorych nie pilnuje zywy zlec.py/czekaj.py (znacznik CZEKAJACY), dostaja
    wykonawce wedlug wiader i kolejnosci jak w zlec.py (wiadra.wybierz). Gdy pierwszenstwo i miejsce ma wykonawca
    lokalny, relay uruchamia go jako odlaczony proces i nie czeka. Zwraca ID paczek, ktorych Antigravity nie
    rusza w tym biegu (przekazane albo juz zarezerwowane przez wykonawce lokalnego)."""
    korzen = Path(lane).parent
    kolej, cfg_wyk = wiadra.kandydaci_kolejki(korzen)
    if not any(n in LOKALNI for n in kolej):
        return set()
    lokalna_api = _lokalna_api(pas, cfg_wyk)
    pomin = set()
    for i in kandydaci:
        folder = lane / "input" / i
        if wiadra.czekajacy(folder):
            continue                                   # pilnuje zlec.py/czekaj.py: on prowadzi przejscia
        if f"{agent}/{i}" in wiadra.paczki_w_toku(korzen, teraz):
            pomin.add(i)                               # wykonawca lokalny juz ja ma (rezerwacja zywego procesu)
            continue
        op = opis_paczki(lane, i, model or "gemini-4-neon-high", pas)
        if "odmowa" in op or "blad" in op:
            continue                                   # odmowe i blad obsluguje zwykla sciezka relaya
        if op.get("repo") and pauza.aktywna(korzen=korzen):
            continue
        nieudani = wiadra.porazki(korzen, agent, i, teraz)
        lista = [n for n in kolej if n not in nieudani]
        if not any(n in LOKALNI for n in lista):
            continue
        if dry_run:
            st = wiadra.stan_kolejki(korzen, cfg_wyk, agent=agent, teraz=teraz, lokalna_api=lokalna_api)
            wybor = next((n for n in lista if st["wykonawcy"][n].get("ma_miejsce")), None)
            if wybor in LOKALNI:
                log(agent, f"[dry-run] {i}: przekazalbym wykonawcy {wybor} (brak czekajacego agenta)")
                pomin.add(i)
            continue
        wybor, st = wiadra.wybierz(korzen, cfg_wyk, lista, agent, i, teraz=teraz, lokalna_api=lokalna_api)
        if wybor not in LOKALNI:
            continue                                   # Antigravity (zwykla sciezka) albo nikt nie ma miejsca
        pid = URUCHOM_WYKONAWCE(polecenie_wykonawcy(agent, i, wybor, korzen, pasy_sciezka))
        if not pid:
            wiadra.zwolnij_rezerwacje(korzen, agent, i)
            log(agent, f"{i}: nie uruchomiono wykonawcy {wybor}; paczka zostaje w kolejce")
            continue
        wiadra.przepisz_rezerwacje(korzen, agent, i, pid)
        pomin.add(i)
        log(agent, f"{i}: brak czekajacego agenta; przekazano wykonawcy {st['wykonawcy'][wybor]['etykieta']} "
                   f"(proces {pid}, relay nie czeka; wynik trafi do _nowe.json)")
    return pomin


def _wyniki_limitu(lane, paczka):
    """Foldery wyniku paczki, gdy wszystkie maja DONE.json ze statusem limit; inaczej []."""
    out = lane / "output"
    foldery = sorted(d for d in out.glob(paczka + "_*") if d.is_dir()) if out.is_dir() else []
    for d in foldery:
        try:
            dane = json.loads((d / "DONE.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return []
        if not isinstance(dane, dict) or dane.get("status") != "limit":
            return []
    return foldery


def _klucz_limitu(foldery):
    """(klucz, czas resetu) najnowszego wyniku limit: klucz z pol limit.*.do; reset = najpozniejsze `do`."""
    try:
        dane = json.loads((foldery[-1] / "DONE.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, IndexError):
        dane = {}
    limit = dane.get("limit") if isinstance(dane.get("limit"), dict) else {}
    do = {k: (v.get("do") if isinstance(v, dict) else None) for k, v in sorted(limit.items())}
    ts = [t for t in (_czas_na_ts(v) for v in do.values()) if t is not None]
    return json.dumps(do, sort_keys=True), (max(ts) if ts else None)


def _odepnij_odebrane(lane, nazwy):
    """Usuwa nazwy folderow z _stan_odbioru.json: nowy wynik pod ta sama nazwa (ten sam dzien) zostanie
    zgloszony przez odbior.py jak kazdy inny."""
    plik = lane / "_stan_odbioru.json"
    try:
        dane = json.loads(plik.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    if isinstance(dane, list):
        dane = {"odebrane": dane}
    if not isinstance(dane, dict) or not any(n in (dane.get("odebrane") or []) for n in nazwy):
        return
    dane["odebrane"] = [n for n in dane.get("odebrane") or [] if n not in nazwy]
    try:
        eksport.zapisz_json(plik, dane)
    except OSError:
        pass


def wznow_po_limicie(agent, lane, pas, stan, teraz, dry_run=False):
    """Paczka z GOTOWA i wynikiem `limit` (bez czekajacego agenta) wraca do kolejki, gdy ktorys wykonawca
    z kolejnosci ma miejsce (wrocila pula albo zwolnilo sie miejsce u innego): stary wynik idzie do output/_limit,
    paczka startuje od nowa. Raz na paczke na reset puli: ponownie dopiero przy innym wyniku limit (inne `do`)
    albo gdy od poprzedniego wznowienia minal czas resetu. Zwraca True, gdy zmienil stan relaya."""
    korzen = Path(lane).parent
    inp = lane / "input"
    if not inp.is_dir():
        return False
    wznowione = stan.get("_wznowione") if isinstance(stan.get("_wznowione"), dict) else {}
    zmieniono = False
    for k in [k for k in wznowione if not (inp / k).is_dir()]:
        del wznowione[k]                            # paczka wycofana albo zarchiwizowana
        zmieniono = True
    st = kolej = cfg_wyk = None
    for p in sorted(inp.iterdir()):
        if not p.is_dir() or p.name.startswith("_") or not (p / "GOTOWA").is_file() or (p / ZNACZNIK_API).is_file():
            continue
        foldery = _wyniki_limitu(lane, p.name)
        if not foldery or wiadra.czekajacy(p):
            continue
        klucz_l, reset_ts = _klucz_limitu(foldery)
        poprz = wznowione.get(p.name) if isinstance(wznowione.get(p.name), dict) else None
        if poprz and poprz.get("klucz") == klucz_l and not (
                reset_ts is not None and isinstance(poprz.get("ts"), (int, float)) and poprz["ts"] < reset_ts <= teraz):
            continue                                # juz wznowiona po tym resecie: bez petli
        if st is None:
            kolej, cfg_wyk = wiadra.kandydaci_kolejki(korzen)
            st = wiadra.stan_kolejki(korzen, cfg_wyk, agent=agent, teraz=teraz, lokalna_api=_lokalna_api(pas, cfg_wyk))
        nieudani = wiadra.porazki(korzen, agent, p.name, teraz)
        kto = next((n for n in kolej if n not in nieudani and st["wykonawcy"][n].get("ma_miejsce")), None)
        if kto is None:
            continue
        etykieta = st["wykonawcy"][kto]["etykieta"]
        if dry_run:
            log(agent, f"[dry-run] {p.name}: wznowilbym paczke po limicie (miejsce: {etykieta})")
            continue
        import wykonawcy
        try:
            przeniesione = wykonawcy._przenies_foldery_limitu(lane, p.name, teraz)
        except OSError as e:
            log(agent, f"{p.name}: nie przeniesiono wyniku limit do output/_limit: {e}")
            continue
        _odepnij_odebrane(lane, [orig.name for _cel, orig in przeniesione])
        try:
            (p / ZNACZNIK_ANTIGRAVITY).unlink()
        except OSError:
            pass
        stan.pop(p.name, None)
        wznowione[p.name] = {"klucz": klucz_l, "ts": teraz}
        stan["_wznowione"] = wznowione
        zmieniono = True
        log(agent, f"{p.name}: wznowienie po limicie (miejsce: {etykieta}); stary wynik w output/_limit")
    if not wznowione:
        stan.pop("_wznowione", None)
    return zmieniono


def limit_bez_czekania(agent, lane, pas, kolejka, wycz_gemini, wycz_claude, stan, teraz, dry_run=False):
    """Obie pule Antigravity wyczerpane: wynik `limit` tylko wtedy, gdy zaden wlaczony wykonawca nie bedzie
    dostepny w ciagu max_czekanie_min (albo paczki pilnuje zlec.py: on przechodzi dalej po kodzie 5).
    W pozostalych przypadkach paczka czeka w kolejce (jeden wpis w logu)."""
    korzen = Path(lane).parent
    czeka_log = stan.get("_czeka_pule") if isinstance(stan.get("_czeka_pule"), dict) else {}
    for k in [k for k in czeka_log if k not in kolejka]:
        del czeka_log[k]
    st = kolej = None
    for i in kolejka:
        kto = None
        if not wiadra.czekajacy(lane / "input" / i):
            if st is None:
                kolej, cfg_wyk = wiadra.kandydaci_kolejki(korzen)
                st = wiadra.stan_kolejki(korzen, cfg_wyk, agent=agent, teraz=teraz,
                                         lokalna_api=_lokalna_api(pas, cfg_wyk))
            nieudani = wiadra.porazki(korzen, agent, i, teraz)
            kto = wiadra.dostepny_w_czasie(st, [n for n in kolej if n not in nieudani])
        if kto:
            if czeka_log.get(i) != kto:
                pref = "[dry-run] " if dry_run else ""
                log(agent, f"{pref}{i} czeka: obie pule Antigravity wyczerpane, ale {st['wykonawcy'][kto]['etykieta']} "
                           f"bedzie dostepny w ciagu {st['max_czekanie_min']:g} min; bez wyniku limit")
                if not dry_run:
                    czeka_log[i] = kto
            continue
        czeka_log.pop(i, None)
        if dry_run:
            log(agent, f"[dry-run] obie pule wyczerpane; dla {i} zapisalbym wynik limit")
        else:
            zapisz_limit(agent, lane, i, wycz_gemini, wycz_claude)
    if czeka_log:
        stan["_czeka_pule"] = czeka_log
    else:
        stan.pop("_czeka_pule", None)


def zbuduj_kopie(agent, lane, pas, paczka, op):
    """Kopia robocza paczki: prace/<ID>/repo + prace/<ID>/BAZA.json. Zgodna i czysta kopia zostaje
    (np. po czekaniu na wzorzec testow). Zwraca dane BAZA.json; None = sekrety (odmowa zapisana)."""
    prace = lane / "prace" / paczka
    repo, plik = prace / "repo", prace / "BAZA.json"
    wyklucz = list(pas.get("wyklucz", []))
    try:
        stara = json.loads(plik.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stara = {}
    zgodna = ((stara.get("hash"), stara.get("porownaj"), stara.get("typ"), stara.get("wykluczone"),
               stara.get("format")) == (op["baza"], op["porownaj"], op["typ"], wyklucz, eksport.FORMAT_BAZY))
    if not (zgodna and eksport.stan_repo(repo)[0] == "czyste"):
        if os.path.lexists(prace):
            eksport.usun(prace, lane)
        prace.mkdir(parents=True)
        pliki, sekrety = eksport.zbuduj_migawke(pas["zrodlo"], op["baza"], repo, wyklucz, lane,
                                                porownaj=op["porownaj"])
        if sekrety:
            eksport.usun(prace, lane)
            odmow(agent, lane, paczka, f"w commicie sa pliki o nazwach sekretow ({', '.join(sekrety)[:200]}); "
                                       f"kopia robocza usunieta")
            return None
        stara = {"plikow": len(pliki), "data": datetime.now().isoformat(timespec="seconds")}
        log(agent, f"{paczka}: kopia robocza prace/{paczka}/repo z {op['baza'][:10]}"
                   + (f" (porownaj {op['porownaj'][:10]})" if op["porownaj"] else "") + f", {len(pliki)} plikow")
    moduly = eksport.zapewnij_moduly(pas, lane, dziennik(agent), agent, repo=repo) if pas.get("moduly") else {}
    testy_cfg = pas.get("testy") if isinstance(pas.get("testy"), dict) else {}
    if pas.get("moduly"):
        testy_dostepne = bool(moduly) and "brak" not in moduly.values()
    else:
        testy_dostepne = bool(testy_cfg.get("polecenia"))
    dane = {"paczka": paczka, "hash": op["baza"], "porownaj": op["porownaj"], "typ": op["typ"],
            "baza_z": op["baza_z"], "zrodlo": str(pas["zrodlo"]),
            "data": stara.get("data") or datetime.now().isoformat(timespec="seconds"),
            "wykluczone": wyklucz, "plikow": stara.get("plikow"), "moduly": moduly,
            "testy_dostepne": testy_dostepne,
            "testy_baza": f"TESTY_BAZA/{op['baza']}", "format": eksport.FORMAT_BAZY}
    eksport.zapisz_json(plik, dane)
    return dane


def _loguj_pauze_paczki(agent, paczka, p, stan=None, dry_run=False):
    """Loguje raz na paczke informacje o czekaniu na koniec pauzy."""
    kto = p.get("kto") or "nieznany"
    do = p.get("do") or "?"
    klucz_pauzy = f"{kto}|{do}"
    if not dry_run and isinstance(stan, dict):
        zalogowane = stan.setdefault("_pauza_zalogowane", {})
        if zalogowane.get(paczka) == klucz_pauzy:
            return
        zalogowane[paczka] = klucz_pauzy
    pref = "[dry-run] " if dry_run else ""
    log(agent, f"{pref}{paczka} czeka: pauza ({kto}) do {do}")


def odcisk_stanu(stan):
    """Wpisy stanu zmieniane przy przygotowaniu paczek (log pauzy, czekanie na moduly): zapis, gdy sie zmienily."""
    return json.dumps({k: stan.get(k) for k in ("_pauza_zalogowane", "_czeka_moduly", "_czeka_pule")},
                      sort_keys=True)


def czekac_na_moduly(agent, paczka, pas, dane, stan):
    """True = nie startuj rozmowy: pas ma testy i moduly, a kopia paczki ma testy_dostepne false (moduly chwilowo
    niedostepne). Czekanie liczy sie od pierwszej odmowy (stan["_czeka_moduly"][ID]) i trwa najwyzej
    CZEKAJ_NA_MODULY_S; potem False (start bez testow). Bez stanu (stan None) nie czekamy: brak miejsca na limit."""
    testy_cfg = pas.get("testy") if isinstance(pas.get("testy"), dict) else {}
    ma_testy = bool(testy_cfg.get("polecenia") or testy_cfg.get("katalog"))
    if not isinstance(stan, dict) or not pas.get("moduly") or not ma_testy:
        return False
    if not isinstance(stan.get("_czeka_moduly"), dict):
        stan["_czeka_moduly"] = {}
    czeka = stan["_czeka_moduly"]
    if dane["testy_dostepne"]:
        czeka.pop(paczka, None)         # moduly wrocily: start z testami
        return False
    teraz = time.time()
    od = czeka.get(paczka)
    if not isinstance(od, (int, float)):
        czeka[paczka] = teraz
        opis = ", ".join(f"{m}: {s}" for m, s in (dane.get("moduly") or {}).items()) or "brak danych"
        log(agent, f"{paczka} czeka: moduly niedostepne ({opis})")
        return True
    if teraz - od >= CZEKAJ_NA_MODULY_S:
        log(agent, f"{paczka}: moduly niedostepne od {CZEKAJ_NA_MODULY_S // 60} min, start bez testow")
        return False
    return True


def przygotuj_paczke(agent, lane, pas, paczka, op, stan=None):
    """Kopia robocza i wzorzec testow przed startem rozmowy. True = mozna zaczac."""
    if not pas.get("zrodlo") or op.get("repo") is False:
        return True                     # paczka bez repozytorium: model pracuje na input\<ID>\, bez kopii
    p = pauza.aktywna(korzen=Path(lane).parent)
    if p:
        _loguj_pauze_paczki(agent, paczka, p, stan=stan)
        return False
    testy_cfg = pas.get("testy") if isinstance(pas.get("testy"), dict) else {}
    testy = bool(testy_cfg.get("katalog") and pas.get("moduly"))
    if testy and eksport.trwa_wzorzec(lane, op["baza"]):
        return False                    # wzorzec liczy sie (moze na tej kopii): kopii nie ruszamy
    try:
        dane = zbuduj_kopie(agent, lane, pas, paczka, op)
        if dane is None:
            return False
        if czekac_na_moduly(agent, paczka, pas, dane, stan):
            return False                # moduly chwilowo niedostepne: nastepny bieg zbuduje kopie od nowa
        if testy and dane["testy_dostepne"]:
            wz = eksport.wzorzec_testow(pas, lane, lane / "prace" / paczka / "repo", op["baza"],
                                        dziennik(agent), agent, ponow_nieudany=False)
            if wz in ("trwa", "uruchomiony"):
                log(agent, f"czekam z {paczka}: liczy sie wzorzec bledow testow dla {op['baza'][:10]}")
                return False
    except Exception as e:
        log(agent, f"{paczka}: kopia robocza nieudana: {type(e).__name__}: {e}")
        return False
    return True


# dane rozmow Antigravity (SQLite, tabela gen_metadata: jeden wiersz na wywolanie modelu; pole 21 = nazwa modelu
# wyswietlana w aplikacji, np. „Gemini 4 Neon (High)”). agentapi nie ma
# polecenia do odczytu limitu („unknown command: call”), wiec licznik wywolan to nasza miara zuzycia.
ROZMOWY_DB = ustawienia.ANTIGRAVITY_ROZMOWY
RE_NAZWA_MODELU = re.compile(rb"\xaa\x01([\x04-\x7f])")


def modele_rozmowy(conv):
    """{nazwa modelu: liczba wywolan} z danych rozmowy; przy bledzie {"_blad": opis}."""
    plik = ROZMOWY_DB / f"{conv}.db"
    if not plik.is_file():
        return {"_blad": f"brak pliku {plik.name}"}
    try:
        import sqlite3
        con = sqlite3.connect(f"{plik.as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            wiersze = [r[0] for r in con.execute("select data from gen_metadata")]
        finally:
            con.close()
    except Exception as e:                          # zablokowana baza, inny schemat w nowej wersji aplikacji
        return {"_blad": f"{type(e).__name__}: {e}"[:300]}
    licznik = {}
    for b in wiersze:
        if not isinstance(b, (bytes, bytearray)):
            continue
        for m in RE_NAZWA_MODELU.finditer(b):
            nazwa = b[m.end():m.end() + m.group(1)[0]]
            # nazwa wyswietlana ma spacje („Gemini 4 Neon (High)”); identyfikatory bez spacji odpadaja
            if len(nazwa) == m.group(1)[0] and re.fullmatch(rb"[A-Z][A-Za-z0-9.()-]*(?: [A-Za-z0-9.()-]+)+", nazwa):
                licznik[nazwa.decode()] = licznik.get(nazwa.decode(), 0) + 1
                break                               # jedna nazwa na wywolanie
    return licznik or {"_blad": f"nie znaleziono nazwy modelu ({len(wiersze)} wywolan)"}


def zapisz_zuzycie(agent, lane, stan):
    """Po zakonczeniu rozmowy (raz na rozmowe): MODEL.json w folderze wyniku kazdej jej paczki
    (faktyczny model z danych Antigravity) i wpis do _logi/pula_<agent>.log."""
    rozmowy = stan.setdefault("_rozmowy", {})
    out = lane / "output"
    zrobione = False
    for conv, info in rozmowy.items():
        if info.get("zalogowane"):
            continue
        gotowe_ = all(any((d / "DONE.json").is_file() for d in out.glob(p + "_*")) for p in info.get("paczki", []))
        if not gotowe_ and not info.get("limit") and time.time() - info.get("start", 0) < 3 * 3600:
            continue
        uzyte = modele_rozmowy(conv)
        wpis = {"czas": datetime.now().isoformat(timespec="seconds"), "wykonawca": "antigravity",
                "rozmowa": conv, **info, "uzyte": uzyte,
                "wywolania": sum(v for k, v in uzyte.items() if not k.startswith("_"))}
        for p in info.get("paczki", []):
            try:
                (lane / "input" / p / ZNACZNIK_ANTIGRAVITY).unlink()
            except OSError:
                pass
            for d in out.glob(p + "_*"):
                try:
                    mj = {
                        "paczka": p, "wykonawca": "antigravity", "rozmowa": conv,
                        "zamowiony": info.get("model"), "uzyte": uzyte,
                        "zrodlo": "dane rozmowy Antigravity (conversations/<rozmowa>.db, gen_metadata)",
                        "czas": wpis["czas"],
                    }
                    if info.get("zastepczy"):
                        mj["zastepczy"] = True
                    (d / "MODEL.json").write_text(json.dumps(mj, ensure_ascii=False, indent=1) + "\n",
                                                  encoding="utf-8")
                except OSError as e:
                    log(agent, f"nie zapisano MODEL.json w {d.name}: {e}")
        zrobione = True
        info["zalogowane"] = True
        try:
            with open(KORZEN / "_logi" / f"pula_{agent}.log", "a", encoding="utf-8") as f:
                f.write(json.dumps(wpis, ensure_ascii=False) + "\n")
        except OSError:
            pass
    return zrobione


def w_toku(lane, stan=None, teraz=None):
    """Zajete miejsca: rozmowy relaya w toku (ktoras paczka ma folder w output bez DONE.json albo rozmowa
    sprzed mniej niz START_S bez folderu) oraz obce foldery w output bez DONE.json (np. bieg reczny)."""
    out = lane / "output"
    bez_done = {
        p.name for p in out.iterdir()
        if p.is_dir() and not p.name.startswith("_") and not (p / "DONE.json").is_file()
    } if out.is_dir() else set()
    teraz = time.time() if teraz is None else teraz
    zajete = []
    for conv, info in (stan or {}).get("_rozmowy", {}).items():
        if info.get("limit"):
            continue
        foldery = {d.name for p in info.get("paczki", []) for d in out.glob(p + "_*")} if out.is_dir() else set()
        if foldery & bez_done:
            zajete.append(conv)
        elif not foldery and teraz - info.get("start", 0) < START_S:
            zajete.append(conv)
        bez_done -= foldery
    return zajete + sorted(bez_done)


def _opis_w_prompcie(paczka, op=None, bez_repo=False):
    """Opis jednej paczki w poleceniu startowym (ASCII)."""
    if op is not None:
        ma_repo = op.get("repo", not bez_repo)
        ma_siec = bool(op.get("siec", False))
    else:
        ma_repo = not bez_repo
        ma_siec = False
    if ma_repo:
        return f"{paczka} (work in prace\\{paczka}\\repo)"
    if ma_siec:
        return f"{paczka} (document package, no repository: use input\\{paczka}\\ only; web research allowed)"
    return f"{paczka} (document package, no repository: use input\\{paczka}\\ only)"


RE_KROK_3A = re.compile(r"^3a\. \*\*Testy:?\*\*.*?(?=\n4\. \*\*Nie wolno ci:\*\*)", re.M | re.S)


def sekcja_testow(pas=None, bez_repo=False):
    """Buduje tresc kroku 3a w INSTRUKCJA.md wedlug konfiguracji pasa.
    None oznacza pozostawienie dotychczasowego tekstu z prompt_antigravity.md (zgodnosc wsteczna: pas z samym `testy.katalog`)."""
    if bez_repo or (isinstance(pas, dict) and (pas.get("bez_repo") or not pas.get("zrodlo"))):
        return "3a. **Testy:** testy niedostępne (pas bez repozytorium). W raporcie wpisz „testy niedostępne”."
    if pas is None:
        return None
    testy_cfg = pas.get("testy") if isinstance(pas.get("testy"), dict) else None
    if not testy_cfg:
        return (
            "3a. **Testy:** testy niedostępne (brak skonfigurowanych testów dla tego pasa). "
            "W raporcie wpisz „testy niedostępne”."
        )
    polecenia = testy_cfg.get("polecenia")
    ma_wzorzec = bool(testy_cfg.get("katalog"))
    if isinstance(polecenia, list) and polecenia:
        pozycje = []
        for poz in polecenia:
            if not isinstance(poz, dict) or not poz.get("polecenie"):
                continue
            opis = str(poz.get("opis") or "").strip()
            kat = str(poz.get("katalog") or ".").strip() or "."
            pol = str(poz["polecenie"]).strip()
            zakres = str(poz.get("zakres") or "calosc").strip()
            etykieta = f"**{opis}** " if opis else ""
            pozycje.append(f"   - {etykieta}(katalog `{kat}`, zakres `{zakres}`): `{pol}`")
        if not pozycje:
            if ma_wzorzec:
                return None
            return (
                "3a. **Testy:** testy niedostępne (brak skonfigurowanych testów dla tego pasa). "
                "W raporcie wpisz „testy niedostępne”."
            )
        linie = [
            "3a. **Testy** (tylko gdy `testy_dostepne` w `BAZA.json` jest `true`; w przeciwnym razie w raporcie: "
            "„testy niedostępne”). Uruchamiasz wyłącznie polecenia z listy poniżej, w podanym katalogu kopii "
            "(katalog `.` oznacza korzeń kopii):",
            *pozycje,
            "",
            "   Zasady:",
            "   - Uruchamiasz wyłącznie polecenia z listy powyżej, w podanym katalogu kopii; nie instalujesz pakietów.",
            "   - Polecenia z zakresem `pliki` uruchamiasz tylko dla plików testów związanych ze zmianą "
            "(w miejsce `{pliki}` wstawiasz konkretne pliki; nie uruchamiasz całego zestawu).",
            "   - Jeśli polecenie z listy zawiera ścieżkę bezwzględną do interpretera, wolno go uruchomić wyłącznie "
            "w tej formie.",
        ]
        if ma_wzorzec:
            linie += [
                "   - Jeśli `TESTY_BAZA\\<hash z BAZA.json>\\` istnieje, liczą się tylko **nowe** błędy względem "
                "wzorca (`tsc.txt`, `vitest.json`). Nie poprawiaj błędów z wzorca i nie twórz brakujących modułów.",
                "   - Jeśli `TESTY_BAZA\\<hash>\\stan.json` nie istnieje albo ma `ok: false`, wyniki traktuj jako "
                "orientacyjne i napisz to w raporcie.",
            ]
        wzorzec_dopisek = " i nowe błędy względem wzorca" if ma_wzorzec else ""
        linie += [
            "   - **Polecenia sprawdzające:** jeśli `PACZKA.md` ma sekcję „Polecenia sprawdzające”, uruchom z niej "
            "tylko te polecenia, które pasują do listy powyżej (porównanie po poleceniu bez części `{pliki}`; "
            "inne pomiń i wymień w raporcie jako pominięte). Do raportu wklej ich wynik w skrócie: liczby "
            f"(błędy, testy, pliki){wzorzec_dopisek}.",
            "   - Typ `kod`: nowe błędy w Twoim zakresie popraw. Jeśli ich nie poprawisz, opisz je w raporcie "
            "i ustaw status `czesciowo`.",
            "   - Po testach `git status --porcelain` w kopii ma pokazywać tylko Twoje zmiany w kodzie "
            "(przy recenzji: nic). Pliki wygenerowane przez testy usuń przed krokiem 6.",
        ]
        return "\n".join(linie)
    if ma_wzorzec:
        return None
    return (
        "3a. **Testy:** testy niedostępne (brak skonfigurowanych testów dla tego pasa). "
        "W raporcie wpisz „testy niedostępne”."
    )


def tekst_promptu(agent, paczki=None, model=None, bez_repo=False, opisy=None, pas=None):
    """Pelna instrukcja trafia do pliku INSTRUKCJA.md w folderze agenta, a agentapi dostaje jedna linie ASCII.
    agentapi na Windows ucina argument na pierwszym znaku nowej linii i psuje polskie znaki."""
    t = PROMPT.read_text(encoding="utf-8")
    t = t[t.index("\n---") + 4:].strip().replace("{FOLDER_PASA}", str(KORZEN / agent)).replace("agent_0015", agent)
    nowy_3a = sekcja_testow(pas=pas, bez_repo=bez_repo)
    if nowy_3a is not None:
        t = RE_KROK_3A.sub(lambda _m: nowy_3a, t, count=1)
    plik = KORZEN / agent / "INSTRUKCJA.md"
    try:
        stary = plik.read_text(encoding="utf-8")
    except OSError:
        stary = None
    if stary != t + "\n":
        plik.write_text(t + "\n", encoding="utf-8")
    sciezka = (KORZEN / agent).as_posix()
    lista = ", ".join(
        _opis_w_prompcie(p, (opisy or {}).get(p), bez_repo=bez_repo)
        for p in paczki or []
    )
    tekst = (f"Process the task-package queue in the folder {sciezka}. First read the file {sciezka}/INSTRUKCJA.md "
             f"(written in Polish) completely and then follow it exactly, step by step. Do not do anything that "
             f"file does not ask for. Write the report in Polish."
             + (f" In this run process ONLY these packages: {lista}." if paczki else "")
             + (f" In DONE.json set the field model to: {model}" if model else ""))
    # jedna linia ASCII: ID paczek sa sprawdzane (RE_ID), ale nic nie moze tu przemycic nowej linii
    return re.sub(r"[\r\n]+", " ", tekst).encode("ascii", "replace").decode("ascii")


def znajdz_agentapi():
    return shutil.which("agentapi")


def uruchom_rozmowe(exe, model, tytul, tekst):
    """agentapi new-conversation; zwraca (kod, stdout, stderr)."""
    # bez --model agentapi bierze 'flash' (sidecar_sdk: model = 'flash'); domyslnie Neon High,
    # effort z pola „Model:” w paczce (kalibracja przez agenta pasma)
    r = subprocess.run([exe, "new-conversation", f"--model={model}", f"--title={tytul}", "--", tekst],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                       creationflags=NO_WINDOW)
    return r.returncode, r.stdout or "", r.stderr or ""


def konfiguracja(agent, sciezka):
    """(wpis pasa, None) albo (None, opis bledu). Klucz pasa w pasy.json = nazwa folderu agenta."""
    try:
        cfg = eksport.wczytaj_config(sciezka)
    except (OSError, ValueError) as e:
        return None, f"nie wczytano {sciezka}: {e}"
    pas = (cfg.get("pasy") or {}).get(agent) if isinstance(cfg, dict) else None
    if not isinstance(pas, dict):
        return None, f"brak wpisu pasa {agent} w {sciezka}; bez niego relay nie zaczyna rozmow"
    pas_wyn = dict(pas)
    md = _scal_model_domyslny(cfg.get("model_domyslny"), pas)
    if md:
        pas_wyn["model_domyslny"] = md
    if pas_wyn.get("bez_repo"):
        return pas_wyn, None            # pas dokumentowy: bez zrodla i kopii roboczych
    if not pas_wyn.get("zrodlo") or not pas_wyn.get("galaz"):
        return None, (f"wpis pasa {agent} bez zrodlo/galaz w {sciezka} (pas bez repozytorium wymaga "
                      f"\"bez_repo\": true)")
    return pas_wyn, None


def _ma_swieze_auto_trwa(folder, teraz):
    znacznik = folder / "AUTO_trwa"
    try:
        return teraz - znacznik.stat().st_mtime < AUTO_TRWA_MAX_S
    except OSError:
        return False


ODBIOR_CZEKA_NA_AUTO_S = 45 * 60    # jak AUTO_CZEKAJ_S w odbior.py


def _limit_w_kolejce(lane, folder):
    """True dla wyniku `limit`, gdy paczka nadal ma GOTOWA (wroci do kolejki); odbior.py rozstrzyga sam."""
    try:
        dane = json.loads((folder / "DONE.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(dane, dict) or dane.get("status") != "limit":
        return False
    id_ = str(dane.get("id") or folder.name.rsplit("_", 1)[0])
    return RE_ID.fullmatch(id_) is not None and (lane / "input" / id_ / "GOTOWA").is_file()


def uruchom_odbior_jesli_trzeba(agent, lane, pasy_sciezka, dry_run, pas=None):
    """Uruchamia w tle odbior.py --pas <agent>, gdy jest wynik z DONE.json jeszcze niezgloszony
    (nie ma go w _stan_odbioru.json). W pasie z bramka czeka na AUTO.json, najwyzej 45 minut."""
    out = lane / "output"
    if not out.is_dir():
        return False
    if pas is None:
        pas, _ = konfiguracja(agent, pasy_sciezka)
    try:
        odebrane = set(json.loads((lane / "_stan_odbioru.json").read_text(encoding="utf-8")).get("odebrane", []))
    except (OSError, ValueError, AttributeError):
        odebrane = set()
    teraz = time.time()
    pauza_akt = pauza.aktywna(korzen=Path(lane).parent)
    czeka = False
    for d in out.iterdir():
        done = d / "DONE.json"
        if not d.is_dir() or d.name.startswith("_") or d.name in odebrane or not done.is_file():
            continue
        if _limit_w_kolejce(lane, d):
            continue                    # wynik limit paczki, ktora czeka w kolejce (odbior co 10 min)
        if pas and pas.get("bramka") and not (d / "AUTO.json").is_file():
            if pauza_akt:
                continue
            try:
                if teraz - done.stat().st_mtime <= ODBIOR_CZEKA_NA_AUTO_S:
                    continue
            except OSError:
                continue
        czeka = True
        break
    if not czeka:
        return False
    if dry_run:
        log(agent, "[dry-run] uruchomilbym odbior.py dla tego pasa", korzen=Path(lane).parent)
        return False
    exe = Path(sys.executable)
    if (exe.parent / "pythonw.exe").is_file():
        exe = exe.parent / "pythonw.exe"
    eksport.uruchom_w_tle([str(exe), "-I", str(Path(__file__).with_name("odbior.py")),
                           "--config", str(pasy_sciezka), "--pas", agent])
    return True


def po_biegu(agent, lane, pasy_sciezka, dry_run, pas=None, teraz=None):
    """Na koncu kazdego biegu relaya: automat bramki, odbior wynikow i panel kolejki (bez modelu)."""
    korzen = Path(lane).parent
    try:
        uruchom_bramke_jesli_trzeba(agent, lane, pasy_sciezka, dry_run, pas=pas)
        uruchom_odbior_jesli_trzeba(agent, lane, pasy_sciezka, dry_run, pas=pas)
    except Exception as e:
        log(agent, f"po_biegu: {type(e).__name__}: {e}", korzen=korzen)
    if not dry_run:
        try:
            panel.odswiez_jesli_trzeba(korzen, teraz=teraz)
        except Exception as e:
            log(agent, f"panel: {type(e).__name__}: {e}", korzen=korzen)


def uruchom_bramke_jesli_trzeba(agent, lane, pasy_sciezka, dry_run, pas=None):
    """Uruchamia w tle odbior_auto.py, gdy pas ma 'bramka' i czeka wynik z DONE.json bez AUTO.json."""
    if pauza.aktywna(korzen=Path(lane).parent):
        return False
    if pas is None:
        pas, _ = konfiguracja(agent, pasy_sciezka)
    if not pas or not pas.get("bramka"):
        return False
    out = lane / "output"
    if not out.is_dir():
        return False
    teraz = time.time()
    czekajace = [
        d for d in out.iterdir()
        if d.is_dir() and not d.name.startswith("_")
        and (d / "DONE.json").is_file()
        and not (d / "AUTO.json").is_file()
        and not _ma_swieze_auto_trwa(d, teraz)
    ]
    if not czekajace:
        return False
    if dry_run:
        log(agent, f"[dry-run] uruchomilbym odbior_auto.py dla {len(czekajace)} wynikow", korzen=Path(lane).parent)
        return False
    exe = Path(sys.executable)
    if (exe.parent / "pythonw.exe").is_file():
        exe = exe.parent / "pythonw.exe"
    cmd = [str(exe), "-I", str(Path(__file__).with_name("odbior_auto.py")),
           "--config", str(pasy_sciezka), "--pas", agent]
    eksport.uruchom_w_tle(cmd)
    log(agent, f"uruchomiono odbior_auto.py w tle ({len(czekajace)} wynikow czeka)", korzen=Path(lane).parent)
    return True


BLOKADA_PASA_MAX_S = 30 * 60    # bieg relaya trwa zwykle sekundy; z budowa kopii i startem rozmow do kilku minut


def zajmij_blokade_pasa(lane):
    """True, gdy ten bieg dostal blokade pasa (<pas>/relay.lock). Martwa blokada (> 30 min) jest przejmowana."""
    plik = lane / "relay.lock"
    for _ in range(2):
        try:
            fd = os.open(plik, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - plik.stat().st_mtime < BLOKADA_PASA_MAX_S:
                    return False
                plik.unlink()
            except OSError:
                return False
            continue
        except OSError:
            return True                      # brak mozliwosci zapisu blokady nie moze zatrzymac kolejki
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        return True
    return False


def zwolnij_blokade_pasa(lane):
    try:
        plik = lane / "relay.lock"
        if plik.read_text().strip() == str(os.getpid()):
            plik.unlink()
    except OSError:
        pass


def main(argv=None):
    """Jeden bieg naraz na pas: harmonogram chodzi co minute, a budowa kopii roboczej moze trwac dluzej."""
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--agent")
    ap.add_argument("--dry-run", action="store_true")
    znane, _ = ap.parse_known_args(argv)
    lane = KORZEN / str(znane.agent or "")
    if znane.dry_run or not znane.agent or not re.fullmatch(r"agent_\d{4}", znane.agent) or not lane.is_dir():
        return _main(argv)
    try:
        (lane / "relay.puls").write_text(datetime.now().isoformat(timespec="seconds") + "\n", encoding="utf-8")
    except OSError:
        pass
    if not zajmij_blokade_pasa(lane):
        return 0                              # poprzedni bieg tego pasa jeszcze trwa
    try:
        return _main(argv)
    finally:
        zwolnij_blokade_pasa(lane)


def _main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--model", default="gemini-4-neon-high",
                    help="identyfikator modelu agentapi (flash_lite|flash|pro|gemini-4-neon-high|...)")
    ap.add_argument("--pasy", help="pasy.json (domyslnie <korzen>/_narzedzia/pasy.json)")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"agent_\d{4}", a.agent):
        return 2
    lane = KORZEN / a.agent
    if not lane.is_dir():
        log(a.agent, f"brak folderu {lane}")
        return 2
    korzen = lane.parent                       # stan wspolny pasow (_logi: odstep startow, okna pul) obok pasa
    pasy_sciezka = Path(a.pasy or PASY or KORZEN / "_narzedzia" / "pasy.json")
    stan_plik = Path(os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR") or lane) / f"relay_stan_{a.agent}.json"
    try:
        stan = json.loads(stan_plik.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stan = {}

    def zapisz_stan():
        try:
            stan_plik.parent.mkdir(parents=True, exist_ok=True)
            stan_plik.write_text(json.dumps(stan, indent=1), encoding="utf-8")
        except OSError as e:
            log(a.agent, f"nie zapisano stanu: {e}")

    def pinguj_jesli_trzeba():
        try:
            okna_pul.sprawdz_i_pinguj(
                korzen, a.agent, pasy_sciezka, exe, uruchom_rozmowe, log,
                dry_run=a.dry_run, teraz=teraz,
            )
        except Exception as e:
            log(a.agent, f"ping_pul: {type(e).__name__}: {e}")

    teraz = time.time()
    exe = znajdz_agentapi()
    if not a.dry_run and sprawdz_postoje(a.agent, lane, stan, teraz):
        zapisz_stan()
    if not a.dry_run and zapisz_zuzycie(a.agent, lane, stan):
        zapisz_stan()
    # paczki z wynikiem limit wracaja do kolejki, gdy ktos ma miejsce (bez pas: nic do zrobienia)
    pas_w, _blad_w = konfiguracja(a.agent, pasy_sciezka)
    if pas_w is not None:
        try:
            if wznow_po_limicie(a.agent, lane, pas_w, stan, teraz, dry_run=a.dry_run) and not a.dry_run:
                zapisz_stan()
        except Exception as e:                      # dyspozytor nie moze zatrzymac zwyklej kolejki
            log(a.agent, f"wznowienie po limicie: {type(e).__name__}: {e}")
    ready = gotowe(lane)
    if not ready:
        pinguj_jesli_trzeba()
        po_biegu(a.agent, lane, pasy_sciezka, a.dry_run, teraz=teraz)
        return 0
    kandydaci = [i for i in ready if teraz - stan.get(i, 0) > PONOW_PO_S]
    if not kandydaci:
        pinguj_jesli_trzeba()
        po_biegu(a.agent, lane, pasy_sciezka, a.dry_run, teraz=teraz)
        return 0
    pas, blad = konfiguracja(a.agent, pasy_sciezka)
    if pas is None:
        if stan.get("_blad_konfiguracji") != blad:       # w logu raz, nie co 5 min
            log(a.agent, f"blad konfiguracji, nie zaczynam rozmow: {blad}")
            if not a.dry_run:
                stan["_blad_konfiguracji"] = blad
                zapisz_stan()
        return 2
    if stan.pop("_blad_konfiguracji", None) and not a.dry_run:
        zapisz_stan()
    # paczki bez czekajacego agenta do wykonawcy lokalnego, gdy ma pierwszenstwo i miejsce
    try:
        przekazane = rozdziel_paczki(a.agent, lane, pas, pasy_sciezka, kandydaci, teraz, dry_run=a.dry_run,
                                     model=a.model)
    except Exception as e:
        log(a.agent, f"dyspozytor: {type(e).__name__}: {e}")
        przekazane = set()
    kandydaci = [i for i in kandydaci if i not in przekazane]
    if not kandydaci:
        pinguj_jesli_trzeba()
        po_biegu(a.agent, lane, pasy_sciezka, a.dry_run, pas=pas, teraz=teraz)
        return 0
    try:
        rownolegle = max(1, int(pas.get("rownolegle", 1)))
    except (TypeError, ValueError):
        rownolegle = 1
    wolne = rownolegle - len(w_toku(lane, stan, teraz))
    if wolne <= 0:
        pinguj_jesli_trzeba()
        po_biegu(a.agent, lane, pasy_sciezka, a.dry_run, pas=pas, teraz=teraz)
        return 0                                   # Antigravity juz pracuje nad paczkami
    if not a.dry_run and not exe:
        log(a.agent, "brak agentapi w PATH (skrypt dziala tylko jako sidecar Antigravity)")
        return 3

    # odmowy (zla Baza/Porownaj/Typ/ID) od razu, bez rozmowy i bez zajmowania miejsca
    opisy = {}
    for i in kandydaci:
        op = opis_paczki(lane, i, a.model, pas)
        if "odmowa" in op:
            if a.dry_run:
                log(a.agent, f"[dry-run] odmowa dla {i}: {op['odmowa']}")
            else:
                odmow(a.agent, lane, i, op["odmowa"])
        elif "blad" in op:
            log(a.agent, f"{i}: {op['blad']}")
        else:
            opisy[i] = op
    kolejka = [i for i in kandydaci if i in opisy]

    pule = wczytaj_pule()
    wycz_gemini = pula_wyczerpana(pule, "gemini", teraz)
    wycz_claude = pula_wyczerpana(pule, "claude", teraz)
    stan_przed = odcisk_stanu(stan)
    if wycz_gemini and wycz_claude:
        # limit tylko, gdy nikt nie bedzie dostepny w ciagu max_czekanie_min
        limit_bez_czekania(a.agent, lane, pas, kolejka, wycz_gemini, wycz_claude, stan, teraz, dry_run=a.dry_run)
        kolejka = []
    elif wycz_gemini or wycz_claude:
        for i in kolejka:
            op = opisy[i]
            pula = pula_modelu(op["model"])
            wycz = wycz_gemini if pula == "gemini" else wycz_claude
            if wycz:
                op["model"] = ZASTEPCZY[pula]
                op["zastepczy"] = True
                op["pula_wyczerpana"] = pula
                op["pula_do"] = wycz.get("do") or "?"

    if not pauza.aktywna(korzen=korzen):
        stan.pop("_pauza_zalogowane", None)

    def gotowa(i):
        op_i = opisy[i]
        if a.dry_run:
            if op_i.get("repo"):
                p = pauza.aktywna(korzen=korzen)
                if p:
                    _loguj_pauze_paczki(a.agent, i, p, dry_run=True)
                    return False
            return True
        return przygotuj_paczke(a.agent, lane, pas, i, op_i, stan=stan)

    # laczenie paczek w jednej rozmowie tylko gdy gotowych paczek jest wiecej niz wolnych miejsc;
    # gdy miejsc wystarcza, kazda paczka dostaje wlasna rozmowe, zeby liczyly sie rownolegle
    grupy, wziete, niegotowe = [], set(), set()
    for n, i in enumerate(kolejka):
        if len(grupy) >= wolne:
            break
        if i in wziete or i in niegotowe:
            continue
        if not gotowa(i):
            niegotowe.add(i)
            continue
        grupa = [i]
        pozostalo_miejsc = wolne - len(grupy)
        for j in kolejka[n + 1:]:
            if sum(1 for k in kolejka[n:] if k not in wziete and k not in niegotowe) <= pozostalo_miejsc:
                break
            if j in wziete or j in niegotowe or klucz(opisy[j]) != klucz(opisy[i]):
                continue
            if gotowa(j):
                grupa.append(j)
                break
            niegotowe.add(j)
        wziete.update(grupa)
        grupy.append(grupa)

    for grupa in grupy:
        op = opisy[grupa[0]]
        if op.get("repo"):
            p = pauza.aktywna(korzen=korzen)
            if p:
                for i in grupa:
                    _loguj_pauze_paczki(a.agent, i, p, stan=stan, dry_run=a.dry_run)
                continue
        # wiadro Antigravity: zeton schodzi przy wyzwoleniu rozmowy; brak zetonu = paczki zostaja
        # z GOTOWA do kolejnego biegu (jedna linia w logu); dry-run tylko sprawdza
        if a.dry_run:
            zetony, _poj, za_s = wiadra.stan_zetonow(korzen, teraz=teraz)
            zeton_ok = zetony > 0
        else:
            zeton_ok, za_s = wiadra.pobierz_zeton(korzen, teraz=teraz)
        if not zeton_ok:
            pref = "[dry-run] " if a.dry_run else ""
            log(a.agent, f"{pref}{', '.join(grupa)} czeka: brak zetonu Antigravity (nastepny za ok. "
                         f"{max(1, -(-za_s // 60))} min)")
            continue
        # odstep miedzy startami rozmow (wszystkie pasy, wspolny znacznik): gdy nie minal, paczki zostaja z GOTOWA
        # i ruszaja w kolejnym biegu; dry-run tylko sprawdza (nie rezerwuje)
        pozostalo = (okna_pul.pozostalo_do_startu(korzen) if a.dry_run
                     else okna_pul.zarezerwuj_start(korzen, agent=a.agent))
        if pozostalo > 0:
            if not a.dry_run:
                wiadra.zwroc_zeton(korzen, teraz=teraz)      # rozmowa nie wystartowala
            pref = "[dry-run] " if a.dry_run else ""
            for i in grupa:
                log(a.agent, f"{pref}{i} czeka: odstep startow (jeszcze {pozostalo} s)")
            continue
        model = op["model"]
        siec_txt = ", siec" if op["siec"] else ""
        zastepczy = any(opisy[i].get("zastepczy") for i in grupa)
        for i in grupa:
            op_i = opisy[i]
            if op_i.get("zastepczy"):
                pref = "[dry-run] " if a.dry_run else ""
                log(a.agent, f"{pref}pula {op_i['pula_wyczerpana']} wyczerpana do {op_i['pula_do']}; "
                             f"{i} idzie na {model}")
        if a.dry_run:
            log(a.agent, f"[dry-run] wyzwolilbym rozmowe ({model}, {op['typ']}, baza {(op['baza'] or '-')[:10]}"
                         f"{siec_txt}) dla: {', '.join(grupa)}")
            continue
        tytul = f"{a.agent} paczki {' '.join(grupa)}"[:80]
        prompt = tekst_promptu(a.agent, grupa, model, opisy=opisy, pas=pas)
        kod, wyjscie, bledy = uruchom_rozmowe(exe, model, tytul, prompt)
        if kod != 0:
            wiadra.zwroc_zeton(korzen, teraz=teraz)          # rozmowa nie wystartowala
            log(a.agent, f"agentapi kod {kod}: {(bledy or wyjscie).strip()[:400]}")
            zapisz_stan()
            return 4
        m = re.search(r'"conversationId"\s*:\s*"([0-9a-fA-F-]{36})"', wyjscie)
        conv = m.group(1) if m else f"bez-id-{int(teraz)}-{grupa[0]}"
        for i in grupa:
            stan[i] = teraz
            if isinstance(stan.get("_czeka_moduly"), dict):
                stan["_czeka_moduly"].pop(i, None)      # start (takze po limicie czekania na moduly)
            try:
                eksport.zapisz_json(lane / "input" / i / ZNACZNIK_ANTIGRAVITY, {
                    "wykonawca": "antigravity", "rozmowa": conv, "model": model, "start": teraz,
                })
            except OSError:
                pass
        wpis_rozmowy = {
            "paczki": grupa, "model": model, "start": teraz,
            "baza": op["baza"], "porownaj": op["porownaj"], "typ": op["typ"], "siec": op["siec"],
        }
        if zastepczy:
            wpis_rozmowy["zastepczy"] = True
        stan.setdefault("_rozmowy", {})[conv] = wpis_rozmowy
        zapisz_stan()
        okna_pul.zarejestruj_uzycie(korzen, model, teraz=teraz, pule=pule, agent=a.agent, log_fn=log)
        log(a.agent, f"rozmowa wyzwolona ({model}, {op['typ']}, baza {(op['baza'] or '-')[:10]}{siec_txt}) "
                     f"dla: {', '.join(grupa)}; rozmowa {m.group(1) if m else '?'}")
    if not a.dry_run and odcisk_stanu(stan) != stan_przed:
        zapisz_stan()
    pinguj_jesli_trzeba()
    po_biegu(a.agent, lane, pasy_sciezka, a.dry_run, pas=pas, teraz=teraz)
    return 0


if __name__ == "__main__":
    sys.exit(main())
