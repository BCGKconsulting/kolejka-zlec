"""Wiadra kolejki: wspolna, ograniczona pula miejsc na wykonawce i bezpiecznik termiczny.

Konfiguracja: sekcja `wiadra` w _narzedzia\\wykonawcy.json (brak sekcji albo klucza = wartosci domyslne):
  "wiadra": {"antigravity": {"pojemnosc": 6, "odnowa_min": 20}, "subskrypcja": {"rownolegle": 2},
             "api": {"rownolegle": 2, "dzienny_limit_usd": 40}, "termika": {"prog_c": 92, "wlaczona": true},
             "lokalne": {"max_razem": 2}, "max_czekanie_min": 60}

Wiadra:
- antigravity: tempo (token bucket). Zeton schodzi tylko przy wyzwoleniu rozmowy przez relay (pobierz_zeton),
  jeden wraca co `odnowa_min`; pingi pul nie zuzywaja zetonu. Brak miejsca takze przy wyczerpanych obu pulach
  (pule.json) albo nieswiezym relay.puls.
- subskrypcja, api: liczba rownoleglych paczek liczona z faktycznego stanu: znacznik WYKONAWCA_API z nazwa
  wykonawcy i zywym procesem (plus krotkie rezerwacje zlec.py z zywym procesem), nie z licznika.
- api: dodatkowo dzienny limit USD: suma koszt_usd dzisiejszych wpisow api w _logi/pula_*.log
  + REZERWA_API_USD na kazda paczke api w toku; po przekroczeniu api jest pelne do polnocy.
- lokalne: `max_razem` obejmuje paczki subskrypcji, paczki api z terminalem i bramki (odbior_auto.py) lacznie.
- termika: odczyt CIM Win32_PerfFormattedData_Counters_ThermalZoneInformation (ukryty PowerShell, pamiec
  podreczna 30 s w _logi/termika.json); praca lokalna nie rusza przy temp >= prog_c albo dlawieniu.

Pliki w <korzen>/_logi/: wiadra.json (zetony, rezerwacje, czekajace; zapis atomowy pod wiadra.lock),
termika.json (pamiec podreczna odczytu), wiadra.log (zdarzenia i ostrzezenia), bramka_czeka.json (bramka
czeka na miejsce pracy lokalnej; czekaj.py nie liczy wtedy czasu oczekiwania na AUTO.json).
wiadra.json ma tez sekcje `porazki` (nieudany wykonawca paczki, 2 h); znacznik input/<ID>/CZEKAJACY
(PID zlec.py/czekaj.py) oznacza paczke pilnowana przez czekajacego agenta (relay jej wtedy nie przekazuje).
"""
import copy
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eksport  # noqa: E402
import okna_pul  # noqa: E402

DOMYSLNE = {
    "antigravity": {"pojemnosc": 6, "odnowa_min": 20},
    "subskrypcja": {"rownolegle": 2},
    "api": {"rownolegle": 2, "dzienny_limit_usd": 40.0},
    "termika": {"prog_c": 92.0, "wlaczona": True},
    "lokalne": {"max_razem": 2},
    "max_czekanie_min": 60,
}
REZERWA_API_USD = 5.0
CO_ILE_S = 30                       # co ile sprawdza ponownie czekajacy zlec.py, bramka i bezpiecznik
TERMIKA_WAZNOSC_S = 30              # pamiec podreczna odczytu temperatury
TERMIKA_CZEKAJ_S = 20 * 60          # najdluzsze czekanie startu lokalnego na spadek temperatury
BRAMKA_CZEKAJ_S = 60 * 60           # najdluzsze czekanie bramki na miejsce pracy lokalnej
TERMIKA_TIMEOUT_S = 20
ZNACZNIK_MAX_S = 6 * 3600           # znacznik przejecia starszy niz 6 h nie zajmuje miejsca (proces zawieszony)
REZERWACJA_MAX_S = 6 * 3600
BRAMKA_BLOKADA_MAX_S = 90 * 60      # jak BLOKADA_MAX_S w odbior_auto.py
BRAMKA_CZEKA_MAX_S = 3 * CO_ILE_S   # znacznik bramka_czeka.json starszy niz 90 s = bramka juz nie czeka
TIMEOUT_DOMYSLNY_MIN = {"subskrypcja": 90, "api": 240}
BLOKADA_MAX_S = 60
BLOKADA_CZEKAJ_S = 5.0
ZNACZNIK_API = "WYKONAWCA_API"
ZNACZNIK_ANTIGRAVITY = "ROZMOWA_TRWA"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ETYKIETY = {"antigravity": "Antigravity", "subskrypcja": "subskrypcja", "api": "API"}

POLECENIE_CIM = (
    "$z = @(Get-CimInstance -ClassName Win32_PerfFormattedData_Counters_ThermalZoneInformation | "
    "Select-Object Name,HighPrecisionTemperature,PercentPassiveLimit); "
    "$c = (Get-CimInstance -ClassName Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average; "
    "@{strefy=$z; cpu=$c} | ConvertTo-Json -Compress -Depth 3"
)


# ---------- konfiguracja ----------

def _liczba(wartosc, domyslna, minimum=None, calkowita=False):
    if isinstance(wartosc, bool) or not isinstance(wartosc, (int, float, str)):
        return domyslna
    try:
        x = float(wartosc)
    except ValueError:
        return domyslna
    if math.isnan(x) or (minimum is not None and x < minimum):
        return domyslna
    return int(x) if calkowita else x


def konfiguracja(cfg_wyk=None):
    """Znormalizowana sekcja `wiadra` z konfiguracji wykonawcow (brak albo zla wartosc = domyslna)."""
    wynik = copy.deepcopy(DOMYSLNE)
    sur = (cfg_wyk or {}).get("wiadra") if isinstance(cfg_wyk, dict) else None
    if not isinstance(sur, dict):
        return wynik
    ag = sur.get("antigravity") if isinstance(sur.get("antigravity"), dict) else {}
    wynik["antigravity"]["pojemnosc"] = _liczba(ag.get("pojemnosc"), 6, 1, True)
    wynik["antigravity"]["odnowa_min"] = _liczba(ag.get("odnowa_min"), 20, 0.01)
    sub = sur.get("subskrypcja") if isinstance(sur.get("subskrypcja"), dict) else {}
    wynik["subskrypcja"]["rownolegle"] = _liczba(sub.get("rownolegle"), 2, 1, True)
    api = sur.get("api") if isinstance(sur.get("api"), dict) else {}
    wynik["api"]["rownolegle"] = _liczba(api.get("rownolegle"), 2, 1, True)
    wynik["api"]["dzienny_limit_usd"] = _liczba(api.get("dzienny_limit_usd"), 40.0, 0)
    ter = sur.get("termika") if isinstance(sur.get("termika"), dict) else {}
    wynik["termika"]["prog_c"] = _liczba(ter.get("prog_c"), 92.0, 1)
    if isinstance(ter.get("wlaczona"), bool):
        wynik["termika"]["wlaczona"] = ter["wlaczona"]
    lok = sur.get("lokalne") if isinstance(sur.get("lokalne"), dict) else {}
    wynik["lokalne"]["max_razem"] = _liczba(lok.get("max_razem"), 2, 1, True)
    wynik["max_czekanie_min"] = _liczba(sur.get("max_czekanie_min"), 60, 0)
    return wynik


def wczytaj_cfg_wyk(korzen):
    import wykonawcy        # leniwie: wykonawcy importuje relay, a relay importuje wiadra
    return wykonawcy.wczytaj_konfiguracje(korzen=korzen)


# ---------- pliki, blokada, log ----------

def plik_stanu(korzen):
    return Path(korzen) / "_logi" / "wiadra.json"


def plik_blokady(korzen):
    return Path(korzen) / "_logi" / "wiadra.lock"


def plik_termiki(korzen):
    return Path(korzen) / "_logi" / "termika.json"


def plik_bramka_czeka(korzen):
    return Path(korzen) / "_logi" / "bramka_czeka.json"


def _json(plik):
    try:
        d = json.loads(Path(plik).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def wczytaj_stan(korzen):
    return _json(plik_stanu(korzen))


def _zapisz_stan(korzen, stan):
    try:
        plik_stanu(korzen).parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik_stanu(korzen), stan)
        return True
    except OSError:
        return False


def _zajmij(korzen):
    return okna_pul._zajmij_blokade(plik_blokady(korzen), BLOKADA_MAX_S, czekaj_s=BLOKADA_CZEKAJ_S)


def _zwolnij(korzen, token):
    okna_pul._zwolnij_blokade(plik_blokady(korzen), token)


def loguj(korzen, tekst, teraz=None):
    """Dopisuje zdarzenie do _logi/wiadra.log (blad zapisu nie zatrzymuje kolejki)."""
    teraz = time.time() if teraz is None else teraz
    linia = f"{datetime.fromtimestamp(teraz).isoformat(timespec='seconds')} {tekst}".replace("\n", " | ")
    try:
        plik = Path(korzen) / "_logi" / "wiadra.log"
        plik.parent.mkdir(parents=True, exist_ok=True)
        with open(plik, "a", encoding="utf-8") as f:
            f.write(linia + "\n")
    except OSError:
        pass


def _czas_na_ts(wartosc):
    if isinstance(wartosc, (int, float)) and not isinstance(wartosc, bool):
        return float(wartosc)
    return okna_pul._czas_na_ts(wartosc)


# ---------- Antigravity: zetony ----------

def _odnow(wpis, cfg_ag, teraz):
    """Stan wiadra zetonow po doliczeniu zetonow, ktore wrocily do `teraz` (zegar cofniety nie dodaje)."""
    poj = cfg_ag["pojemnosc"]
    okres = cfg_ag["odnowa_min"] * 60.0
    wpis = wpis if isinstance(wpis, dict) else {}
    z = wpis.get("zetony")
    od = _czas_na_ts(wpis.get("od"))
    if isinstance(z, bool) or not isinstance(z, (int, float)) or od is None:
        return {"zetony": poj, "od": teraz}
    z = max(0, min(poj, int(z)))
    if z >= poj:
        return {"zetony": poj, "od": teraz}
    od = min(od, teraz)
    n = int((teraz - od) // okres)
    z = min(poj, z + n)
    return {"zetony": z, "od": teraz if z >= poj else od + n * okres}


def stan_zetonow(korzen, cfg=None, teraz=None, stan=None):
    """(zetony, pojemnosc, sekundy do powrotu nastepnego zetonu albo 0 przy pelnym wiadrze). Tylko odczyt."""
    teraz = time.time() if teraz is None else float(teraz)
    cfg = cfg or konfiguracja(wczytaj_cfg_wyk(korzen))
    stan = wczytaj_stan(korzen) if stan is None else stan
    w = _odnow(stan.get("antigravity"), cfg["antigravity"], teraz)
    poj = cfg["antigravity"]["pojemnosc"]
    za = 0 if w["zetony"] >= poj else max(0, math.ceil(w["od"] + cfg["antigravity"]["odnowa_min"] * 60 - teraz))
    return w["zetony"], poj, za


def pobierz_zeton(korzen, teraz=None, cfg=None):
    """Zuzywa zeton przy wyzwoleniu rozmowy (relay). Zwraca (True, 0) albo (False, sekundy do nastepnego).
    Brak folderu _logi nie zatrzymuje kolejki (True); zajeta blokada daje (False, 0): proba w nastepnym biegu."""
    teraz = time.time() if teraz is None else float(teraz)
    cfg = cfg or konfiguracja(wczytaj_cfg_wyk(korzen))
    try:
        plik_stanu(korzen).parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return True, 0
    token = _zajmij(korzen)
    if token is None:
        return False, 0
    try:
        stan = wczytaj_stan(korzen)
        w = _odnow(stan.get("antigravity"), cfg["antigravity"], teraz)
        if w["zetony"] <= 0:
            stan["antigravity"] = w
            _zapisz_stan(korzen, stan)
            return False, max(1, math.ceil(w["od"] + cfg["antigravity"]["odnowa_min"] * 60 - teraz))
        if w["zetony"] >= cfg["antigravity"]["pojemnosc"]:
            w["od"] = teraz                       # pierwszy zeton wraca odnowa_min po tym starcie
        w["zetony"] -= 1
        stan["antigravity"] = w
        _zapisz_stan(korzen, stan)
        return True, 0
    finally:
        _zwolnij(korzen, token)


def zwroc_zeton(korzen, teraz=None, cfg=None):
    """Oddaje zeton, gdy rozmowa jednak nie wystartowala (odstep startow, blad agentapi)."""
    teraz = time.time() if teraz is None else float(teraz)
    cfg = cfg or konfiguracja(wczytaj_cfg_wyk(korzen))
    token = _zajmij(korzen)
    if token is None:
        return False
    try:
        stan = wczytaj_stan(korzen)
        w = _odnow(stan.get("antigravity"), cfg["antigravity"], teraz)
        w["zetony"] = min(cfg["antigravity"]["pojemnosc"], w["zetony"] + 1)
        if w["zetony"] >= cfg["antigravity"]["pojemnosc"]:
            w["od"] = teraz
        stan["antigravity"] = w
        return _zapisz_stan(korzen, stan)
    finally:
        _zwolnij(korzen, token)


# ---------- stan faktyczny: procesy, znaczniki, rezerwacje ----------

def _pid_zyje_systemowo(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    uchwyt = k32.OpenProcess(0x1000, False, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
    if not uchwyt:
        return ctypes.get_last_error() == 5                  # brak dostepu: proces istnieje
    try:
        kod = wintypes.DWORD()
        if not k32.GetExitCodeProcess(uchwyt, ctypes.byref(kod)):
            return True
        return kod.value == 259                              # STILL_ACTIVE
    finally:
        k32.CloseHandle(uchwyt)


PID_ZYJE = _pid_zyje_systemowo      # testy podmieniaja


def _pasy(korzen):
    try:
        return sorted(p for p in Path(korzen).iterdir() if p.is_dir() and p.name.startswith("agent_"))
    except OSError:
        return []


def paczki_w_toku(korzen, teraz=None, stan=None):
    """Paczki wykonawcow lokalnych w toku: {"<agent>/<id>": {wykonawca, konto, start, lokalna, pid}}.
    Zrodla: znaczniki WYKONAWCA_API z zywym procesem i rezerwacje zlec.py z zywym procesem."""
    teraz = time.time() if teraz is None else float(teraz)
    wynik = {}
    for lane in _pasy(korzen):
        inp = lane / "input"
        if not inp.is_dir():
            continue
        for znacznik in inp.glob(f"*/{ZNACZNIK_API}"):
            d = _json(znacznik)
            wyk = str(d.get("wykonawca") or "api").strip().lower()
            start = _czas_na_ts(d.get("start"))
            if start is None:
                try:
                    start = znacznik.stat().st_mtime
                except OSError:
                    continue
            if teraz - start > ZNACZNIK_MAX_S or not PID_ZYJE(d.get("pid")):
                continue
            lokalna = d.get("lokalna")
            wynik[f"{lane.name}/{znacznik.parent.name}"] = {
                "wykonawca": wyk, "konto": d.get("konto"), "start": start, "pid": d.get("pid"),
                "lokalna": True if lokalna is None else bool(lokalna),
            }
    stan = wczytaj_stan(korzen) if stan is None else stan
    for klucz, r in (stan.get("rezerwacje") or {}).items():
        if klucz in wynik or not isinstance(r, dict):
            continue
        start = _czas_na_ts(r.get("start"))
        if start is None or teraz - start > REZERWACJA_MAX_S or not PID_ZYJE(r.get("pid")):
            continue
        wynik[klucz] = {"wykonawca": str(r.get("wykonawca") or ""), "konto": r.get("konto"), "start": start,
                        "pid": r.get("pid"), "lokalna": bool(r.get("lokalna", True))}
    return wynik


def bramka_trwa(korzen, teraz=None):
    """True, gdy trwa bramka (swieza _logi/bramka.lock), ktora nie czeka na miejsce pracy lokalnej."""
    teraz = time.time() if teraz is None else float(teraz)
    try:
        if teraz - (Path(korzen) / "_logi" / "bramka.lock").stat().st_mtime >= BRAMKA_BLOKADA_MAX_S:
            return False
    except OSError:
        return False
    return bramka_czeka(korzen, teraz) is None


def bramka_czeka(korzen, teraz=None):
    """Wpis bramka_czeka.json, gdy bramka czeka na miejsce pracy lokalnej (swiezy znacznik); inaczej None."""
    teraz = time.time() if teraz is None else float(teraz)
    d = _json(plik_bramka_czeka(korzen))
    ts = _czas_na_ts(d.get("ts"))
    if ts is None or teraz - ts >= BRAMKA_CZEKA_MAX_S:
        return None
    return d


def czekajace_zlec(korzen, teraz=None, stan=None):
    """Paczki trzymane przez czekajacy zlec.py (zywy proces): {"<agent>/<id>": {od, pid}}."""
    teraz = time.time() if teraz is None else float(teraz)
    stan = wczytaj_stan(korzen) if stan is None else stan
    wynik = {}
    for klucz, w in (stan.get("czekajace") or {}).items():
        if isinstance(w, dict) and PID_ZYJE(w.get("pid")):
            wynik[klucz] = w
    return wynik


def kolejka_antigravity(korzen, teraz=None):
    """Liczba paczek z GOTOWA czekajacych na start w Antigravity (wszystkie pasy)."""
    teraz = time.time() if teraz is None else float(teraz)
    ile = 0
    for lane in _pasy(korzen):
        inp, out = lane / "input", lane / "output"
        if not inp.is_dir():
            continue
        for p in inp.iterdir():
            if not p.is_dir() or p.name.startswith("_") or not (p / "GOTOWA").is_file():
                continue
            if (p / ZNACZNIK_API).is_file() or (out.is_dir() and any(out.glob(p.name + "_*"))):
                continue
            try:
                if teraz - (p / ZNACZNIK_ANTIGRAVITY).stat().st_mtime < 2 * 3600:
                    continue
            except OSError:
                pass
            ile += 1
    return ile


def wydatek_api_dzis(korzen, teraz=None):
    """Suma koszt_usd dzisiejszych (czas lokalny) wpisow wykonawcy api w _logi/pula_*.log."""
    teraz = time.time() if teraz is None else float(teraz)
    dzis = datetime.fromtimestamp(teraz).date().isoformat()
    suma = 0.0
    for plik in sorted((Path(korzen) / "_logi").glob("pula_*.log")):
        try:
            linie = plik.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for linia in linie:
            try:
                w = json.loads(linia)
            except ValueError:
                continue
            if not isinstance(w, dict) or str(w.get("wykonawca") or "").lower() != "api":
                continue
            if not str(w.get("czas") or "").startswith(dzis):
                continue
            k = w.get("koszt_usd")
            if isinstance(k, (int, float)) and not isinstance(k, bool):
                suma += float(k)
    return round(suma, 4)


def _do_polnocy_s(teraz):
    d = datetime.fromtimestamp(teraz)
    polnoc = datetime(d.year, d.month, d.day) + timedelta(days=1)
    return max(1, math.ceil(polnoc.timestamp() - teraz))


def _wyczerpana(pule, klucz, teraz):
    w = pule.get(klucz) if isinstance(pule, dict) else None
    do = _czas_na_ts(w.get("do")) if isinstance(w, dict) else None
    return do if do is not None and teraz < do else None


def _puls_swiezy(lane, teraz):
    import czekaj
    return czekaj.kolejka_zyje(lane, teraz=teraz)


# ---------- stan kolejki (wszystkie wiadra naraz) ----------

def stan_kolejki(korzen, cfg_wyk=None, agent=None, teraz=None, pomiar=None, lokalna_api=None):
    """Migawka wszystkich wiader. `agent`: pas zlecajacy (puls Antigravity tego pasa; bez agenta: dowolny pas).
    `lokalna_api`: czy paczka api tego zlecenia zajmie miejsce pracy lokalnej (None: wg api.terminal)."""
    teraz = time.time() if teraz is None else float(teraz)
    korzen = Path(korzen)
    cfg_wyk = cfg_wyk if cfg_wyk is not None else wczytaj_cfg_wyk(korzen)
    cfg = konfiguracja(cfg_wyk)
    wl = cfg_wyk.get("wlaczone") or {}
    stan = wczytaj_stan(korzen)
    pule = _json(korzen / "_logi" / "pule.json")
    w_toku = paczki_w_toku(korzen, teraz, stan=stan)
    czeka_zlec = czekajace_zlec(korzen, teraz, stan=stan)

    lok_paczki = [w for w in w_toku.values() if w["lokalna"] and w["wykonawca"] in ("subskrypcja", "api")]
    bramka = bramka_trwa(korzen, teraz)
    lok_n = len(lok_paczki) + (1 if bramka else 0)
    lok_max = cfg["lokalne"]["max_razem"]
    lok_wolne = lok_n < lok_max

    def najpozniej(nazwa, paczki):
        """Gorne oszacowanie zwolnienia miejsca: start najstarszej paczki + timeout wykonawcy."""
        t_min = TIMEOUT_DOMYSLNY_MIN[nazwa]
        if nazwa == "subskrypcja":
            t_min = _liczba(((cfg_wyk.get("subskrypcja") or {}).get("timeout_min")), t_min, 1)
        konce = [p["start"] + t_min * 60 - teraz for p in paczki]
        return max(60, math.ceil(min(konce))) if konce else None

    # antigravity
    zet, poj, za_zeton = stan_zetonow(korzen, cfg=cfg, teraz=teraz, stan=stan)
    wycz = [d for d in (_wyczerpana(pule, "gemini", teraz), _wyczerpana(pule, "claude", teraz)) if d]
    pule_do = max(wycz) if len(wycz) == 2 else None
    lanes = [korzen / agent] if agent else _pasy(korzen)
    puls = any(_puls_swiezy(lane, teraz) for lane in lanes)
    ag = {"nazwa": "antigravity", "etykieta": "Antigravity", "wlaczony": bool(wl.get("antigravity", False)),
          "w_toku": poj - zet, "pojemnosc": poj, "wolne": zet, "puls": puls, "pule_do": pule_do,
          "czeka": kolejka_antigravity(korzen, teraz), "nastepne_s": za_zeton if zet < poj else 0}
    ag["ma_miejsce"] = ag["wlaczony"] and zet > 0 and pule_do is None and puls
    if not ag["wlaczony"]:
        ag.update(dostepny=False, powod="wylaczony", za_s=None)
    elif not puls:
        ag.update(dostepny=False, powod="kolejka nie odbiera (brak swiezego relay.puls)", za_s=None)
    elif ag["ma_miejsce"]:
        ag.update(dostepny=True, powod="", za_s=0)
    else:
        czekanie = max(za_zeton if zet <= 0 else 0, math.ceil(pule_do - teraz) if pule_do else 0)
        powod = "wyczerpane obie pule" if pule_do else "brak zetonu"
        ag.update(dostepny=True, powod=powod, za_s=czekanie)

    # subskrypcja
    import wykonawcy
    konto, _cfg_dir = wykonawcy.aktywne_konto_subskrypcji(cfg_wyk)
    sub_paczki = [w for w in w_toku.values() if w["wykonawca"] == "subskrypcja"]
    sub_max = cfg["subskrypcja"]["rownolegle"]
    blok = _wyczerpana(pule, wykonawcy.klucz_blokady_subskrypcji(konto), teraz) if konto else None
    sub = {"nazwa": "subskrypcja", "etykieta": f"subskrypcja {konto}" if konto else "subskrypcja",
           "wlaczony": bool(konto), "konto": konto, "w_toku": len(sub_paczki), "pojemnosc": sub_max,
           "wolne": max(0, sub_max - len(sub_paczki)), "blokada_do": blok, "czeka": 0}
    sub["ma_miejsce"] = bool(konto) and blok is None and len(sub_paczki) < sub_max and lok_wolne
    if not konto:
        sub.update(dostepny=False, powod="wylaczona albo brak konta", za_s=None)
    elif sub["ma_miejsce"]:
        sub.update(dostepny=True, powod="", za_s=0)
    elif blok is not None:
        sub.update(dostepny=True, powod="blokada limitu konta", za_s=max(1, math.ceil(blok - teraz)))
    elif len(sub_paczki) >= sub_max:
        sub.update(dostepny=True, powod="pelna", za_s=None, najpozniej_s=najpozniej("subskrypcja", sub_paczki))
    else:
        sub.update(dostepny=True, powod="pelna praca lokalna", za_s=None,
                   najpozniej_s=najpozniej("subskrypcja", lok_paczki) if lok_paczki else BRAMKA_BLOKADA_MAX_S)

    # api
    api_paczki = [w for w in w_toku.values() if w["wykonawca"] == "api"]
    api_max = cfg["api"]["rownolegle"]
    limit_usd = cfg["api"]["dzienny_limit_usd"]
    wydane = wydatek_api_dzis(korzen, teraz)
    obciazenie = wydane + REZERWA_API_USD * len(api_paczki)
    if lokalna_api is None:
        lokalna_api = wykonawcy._tryb_terminala(cfg_wyk.get("api") or {}) == "zawsze"
    api = {"nazwa": "api", "etykieta": "API", "wlaczony": bool(wl.get("api", False)), "w_toku": len(api_paczki),
           "pojemnosc": api_max, "wolne": max(0, api_max - len(api_paczki)), "wydane": wydane,
           "limit_usd": limit_usd, "czeka": 0, "lokalna": bool(lokalna_api)}
    api["ma_miejsce"] = (api["wlaczony"] and len(api_paczki) < api_max and obciazenie < limit_usd
                         and (lok_wolne or not lokalna_api))
    if not api["wlaczony"]:
        api.update(dostepny=False, powod="wylaczone", za_s=None)
    elif api["ma_miejsce"]:
        api.update(dostepny=True, powod="", za_s=0)
    elif wydane >= limit_usd:
        api.update(dostepny=True, powod="dzienny limit USD", za_s=_do_polnocy_s(teraz))
    elif len(api_paczki) >= api_max or obciazenie >= limit_usd:
        powod = "pelne" if len(api_paczki) >= api_max else "rezerwa dziennego limitu USD"
        api.update(dostepny=True, powod=powod, za_s=None, najpozniej_s=najpozniej("api", api_paczki))
    else:
        api.update(dostepny=True, powod="pelna praca lokalna", za_s=None,
                   najpozniej_s=najpozniej("api", lok_paczki) if lok_paczki else BRAMKA_BLOKADA_MAX_S)

    ter = cfg["termika"]
    wynik = {
        "teraz": teraz,
        "wykonawcy": {"antigravity": ag, "subskrypcja": sub, "api": api},
        "kolejnosc": list(cfg_wyk.get("kolejnosc") or []),
        "lokalne": {"w_toku": lok_n, "max": lok_max, "bramka": bramka, "wolne": lok_wolne},
        "czekajace": len(czeka_zlec),
        "termika": {"prog_c": ter["prog_c"], "wlaczona": ter["wlaczona"], "pomiar": pomiar,
                    "bezpiecznik": czy_goraco(pomiar, cfg)},
        "max_czekanie_min": cfg["max_czekanie_min"],
    }
    return wynik


def szacunek(stan, kandydaci):
    """Najblizsze miejsce wsrod kandydatow: (nazwa, sekundy albo None, mozliwy_nieznany).
    sekundy: najkrotszy znany czas; None, gdy zaden kandydat nie ma znanego czasu.
    mozliwy_nieznany: ktorys kandydat zwolni miejsce w nieznanym czasie (po zakonczeniu paczki w toku).
    Gdy nikt nie bedzie dostepny: (None, None, False)."""
    znane, nieznane = [], []
    for n in kandydaci:
        w = (stan.get("wykonawcy") or {}).get(n)
        if not w or not w.get("dostepny"):
            continue
        if w.get("za_s") is None:
            nieznane.append(n)
        else:
            znane.append((w["za_s"], n))
    if znane:
        s, n = min(znane)
        return n, s, bool(nieznane)
    if nieznane:
        return nieznane[0], None, True
    return None, None, False


def _min_txt(s):
    return f"{max(1, math.ceil(s / 60))} min" if s is not None else "?"


def opis_najblizszego(stan, kandydaci):
    n, s, _ = szacunek(stan, kandydaci)
    if n is None:
        return "brak: zaden wykonawca nie bedzie dostepny (wylaczeni albo zablokowani)"
    w = stan["wykonawcy"][n]
    if s is not None:
        return f"{w['etykieta']} za ok. {_min_txt(s)} ({w.get('powod') or 'wolne'})"
    naj = w.get("najpozniej_s")
    naj_txt = f", najpozniej za ok. {_min_txt(naj)}" if naj else ""
    return f"{w['etykieta']} po zakonczeniu paczki w toku ({w.get('powod')}{naj_txt})"


# ---------- rezerwacja miejsca i czekajace paczki ----------

def wybierz(korzen, cfg_wyk, kandydaci, agent, id_, teraz=None, pomiar=None, lokalna_api=None):
    """Pod blokada: pierwszy kandydat z miejscem. Dla subskrypcja/api zapisuje rezerwacje (pid tego procesu),
    zeby rownolegly zlec.py nie zajal tego samego miejsca. Zwraca (nazwa albo None, stan)."""
    teraz = time.time() if teraz is None else float(teraz)
    token = _zajmij(korzen)
    try:
        st = stan_kolejki(korzen, cfg_wyk, agent=agent, teraz=teraz, pomiar=pomiar, lokalna_api=lokalna_api)
        for n in kandydaci:
            w = st["wykonawcy"].get(n)
            if not w or not w.get("ma_miejsce"):
                continue
            if n in ("subskrypcja", "api") and token is not None:
                s = wczytaj_stan(korzen)
                rez = s.setdefault("rezerwacje", {})
                lokalna = n == "subskrypcja" or st["wykonawcy"]["api"]["lokalna"]
                rez[f"{agent}/{id_}"] = {"wykonawca": n, "konto": w.get("konto"), "pid": os.getpid(),
                                         "start": teraz, "lokalna": lokalna}
                _wyczysc_martwe(s, teraz)
                _zapisz_stan(korzen, s)
            return n, st
        return None, st
    finally:
        if token is not None:
            _zwolnij(korzen, token)


def _wyczysc_martwe(s, teraz):
    for sekcja, max_s in (("rezerwacje", REZERWACJA_MAX_S), ("czekajace", None)):
        wpisy = s.get(sekcja)
        if not isinstance(wpisy, dict):
            continue
        for k in list(wpisy):
            w = wpisy[k]
            start = _czas_na_ts(w.get("start") if sekcja == "rezerwacje" else w.get("od")) if isinstance(
                w, dict) else None
            if not isinstance(w, dict) or not PID_ZYJE(w.get("pid")) or (
                    max_s is not None and (start is None or teraz - start > max_s)):
                del wpisy[k]
        if not wpisy:
            s.pop(sekcja, None)


def _zmien_wpis(korzen, sekcja, klucz, wartosc):
    token = _zajmij(korzen)
    try:
        s = wczytaj_stan(korzen)
        wpisy = s.setdefault(sekcja, {})
        if wartosc is None:
            wpisy.pop(klucz, None)
        else:
            wpisy[klucz] = wartosc
        if not wpisy:
            s.pop(sekcja, None)
        _zapisz_stan(korzen, s)
    finally:
        if token is not None:
            _zwolnij(korzen, token)


def zwolnij_rezerwacje(korzen, agent, id_):
    _zmien_wpis(korzen, "rezerwacje", f"{agent}/{id_}", None)


def przepisz_rezerwacje(korzen, agent, id_, pid, wykonawca=None, lokalna=True):
    """Rezerwacja miejsca przechodzi na proces wykonawcy uruchomiony przez relay: relay konczy
    bieg od razu, a miejsce zajmuje odlaczony proces. Brak rezerwacji, gdy podano wykonawce: tworzy nowa."""
    token = _zajmij(korzen)
    try:
        s = wczytaj_stan(korzen)
        rez = s.setdefault("rezerwacje", {})
        klucz = f"{agent}/{id_}"
        w = rez.get(klucz)
        if isinstance(w, dict):
            w["pid"] = pid
        elif wykonawca:
            rez[klucz] = {"wykonawca": wykonawca, "konto": None, "pid": pid, "start": time.time(),
                          "lokalna": bool(lokalna)}
        else:
            if not rez:
                s.pop("rezerwacje", None)
            return False
        _zapisz_stan(korzen, s)
        return True
    finally:
        if token is not None:
            _zwolnij(korzen, token)


# ---------- paczki bez czekajacego agenta ----------

ZNACZNIK_CZEKAJACY = "CZEKAJACY"    # w input/<ID>: zlec.py albo czekaj.py pilnuje paczki (pid, kto, od)
PORAZKA_MAX_S = 2 * 3600            # nieudany wykonawca nie dostaje tej samej paczki ponownie przez 2 h


def czekajacy(folder):
    """Wpis znacznika CZEKAJACY, gdy paczki pilnuje zywy proces zlec.py/czekaj.py; inaczej None."""
    d = _json(Path(folder) / ZNACZNIK_CZEKAJACY)
    return d if d and PID_ZYJE(d.get("pid")) else None


def oznacz_czekajacego(folder, kto, teraz=None):
    """Stawia znacznik CZEKAJACY z PID-em tego procesu. Gdy paczki pilnuje juz inny zywy proces albo ten sam
    (zlec.py wola czekaj.czekaj w tym samym procesie), niczego nie zmienia i zwraca False."""
    folder = Path(folder)
    if not folder.is_dir() or czekajacy(folder):
        return False
    teraz = time.time() if teraz is None else float(teraz)
    try:
        eksport.zapisz_json(folder / ZNACZNIK_CZEKAJACY,
                            {"pid": os.getpid(), "kto": kto, "od": datetime.fromtimestamp(teraz).isoformat(
                                timespec="seconds")})
        return True
    except OSError:
        return False


def zdejmij_czekajacego(folder):
    """Usuwa znacznik CZEKAJACY, jesli postawil go ten proces."""
    plik = Path(folder) / ZNACZNIK_CZEKAJACY
    try:
        if _json(plik).get("pid") == os.getpid():
            plik.unlink()
    except OSError:
        pass


def zapisz_porazke(korzen, agent, id_, wykonawca, teraz=None):
    """Nieudany wykonawca paczki: relay nie przekaze mu tej paczki ponownie przez PORAZKA_MAX_S (bez petli)."""
    teraz = time.time() if teraz is None else float(teraz)
    token = _zajmij(korzen)
    try:
        s = wczytaj_stan(korzen)
        por = s.setdefault("porazki", {})
        for k in list(por):
            wpisy = por[k] if isinstance(por[k], dict) else {}
            wpisy = {n: ts for n, ts in wpisy.items()
                     if isinstance(ts, (int, float)) and 0 <= teraz - ts < PORAZKA_MAX_S}
            if wpisy:
                por[k] = wpisy
            else:
                del por[k]
        por.setdefault(f"{agent}/{id_}", {})[wykonawca] = teraz
        _zapisz_stan(korzen, s)
    finally:
        if token is not None:
            _zwolnij(korzen, token)


def porazki(korzen, agent, id_, teraz=None, stan=None):
    """Wykonawcy, ktorzy w ciagu PORAZKA_MAX_S nie wykonali tej paczki."""
    teraz = time.time() if teraz is None else float(teraz)
    stan = wczytaj_stan(korzen) if stan is None else stan
    wpisy = ((stan.get("porazki") or {}).get(f"{agent}/{id_}")) or {}
    if not isinstance(wpisy, dict):
        return set()
    return {n for n, ts in wpisy.items() if isinstance(ts, (int, float)) and 0 <= teraz - ts < PORAZKA_MAX_S}


def kandydaci_kolejki(korzen, cfg_wyk=None):
    """(kandydaci, cfg_wyk) dla paczek bez czekajacego agenta: wlaczeni wykonawcy w kolejnosci z wykonawcy.json
    (jak zlec.py --wykonawca auto). Bez pliku wykonawcy.json relay dziala jak dotad: tylko Antigravity
    (wykonawcy lokalni ruszaja z relaya tylko przy jawnej konfiguracji)."""
    import wykonawcy
    cfg_wyk = cfg_wyk if cfg_wyk is not None else wczytaj_cfg_wyk(korzen)
    if not wykonawcy.sciezka_konfiguracji(korzen=korzen).is_file():
        return (["antigravity"] if (cfg_wyk.get("wlaczone") or {}).get("antigravity", False) else []), cfg_wyk
    return wykonawcy.kandydaci_auto(cfg_wyk), cfg_wyk


def dostepny_w_czasie(stan, kandydaci):
    """Pierwszy kandydat, ktory ma miejsce teraz albo bedzie je mial w ciagu max_czekanie_min; None, gdy nikt.
    Kandydat zajety paczka w toku (czas nieznany) liczy sie jako dostepny: miejsce zwolni sie po tej paczce."""
    maks_s = stan.get("max_czekanie_min", DOMYSLNE["max_czekanie_min"]) * 60
    for n in kandydaci:
        w = (stan.get("wykonawcy") or {}).get(n)
        if not w or not w.get("dostepny"):
            continue
        if w.get("ma_miejsce") or w.get("za_s") is None or w["za_s"] <= maks_s:
            return n
    return None


def kto_przejmie(korzen, agent, id_, teraz=None, lokalna_api=None):
    """Wykonawca, ktory przejmie paczke bez czekajacego agenta w ciagu max_czekanie_min (z pominieciem
    wykonawcow, ktorym ta paczka sie nie udala), albo None. Uzywaja: relay (status limit), odbior.py
    i czekaj.py (powiadomienia)."""
    teraz = time.time() if teraz is None else float(teraz)
    kandydaci, cfg_wyk = kandydaci_kolejki(korzen)
    stan = wczytaj_stan(korzen)
    nieudani = porazki(korzen, agent, id_, teraz, stan=stan)
    kandydaci = [n for n in kandydaci if n not in nieudani]
    if not kandydaci:
        return None
    st = stan_kolejki(korzen, cfg_wyk, agent=agent, teraz=teraz, lokalna_api=lokalna_api)
    return dostepny_w_czasie(st, kandydaci)


def zapisz_czekanie(korzen, agent, id_, teraz=None):
    teraz = time.time() if teraz is None else float(teraz)
    _zmien_wpis(korzen, "czekajace", f"{agent}/{id_}", {"pid": os.getpid(), "od": teraz})


def usun_czekanie(korzen, agent, id_):
    _zmien_wpis(korzen, "czekajace", f"{agent}/{id_}", None)


# ---------- termika ----------

def parsuj_cim(tekst):
    """JSON z POLECENIE_CIM -> {temp_c, dlawienie, cpu_proc, strefa}. Bez stref: ValueError."""
    dane = json.loads(tekst)
    strefy = dane.get("strefy") if isinstance(dane, dict) else None
    if isinstance(strefy, dict):
        strefy = [strefy]
    najw, strefa, dlawienie = None, None, False
    for s in strefy or []:
        if not isinstance(s, dict):
            continue
        hpt = s.get("HighPrecisionTemperature")
        if isinstance(hpt, (int, float)) and hpt > 0:
            t = round(hpt / 10.0 - 273.15, 2)
            if najw is None or t > najw:
                najw, strefa = t, s.get("Name")
        ppl = s.get("PercentPassiveLimit")
        if isinstance(ppl, (int, float)) and ppl < 100:
            dlawienie = True
    if najw is None:
        raise ValueError("brak stref termicznych z temperatura")
    cpu = dane.get("cpu")
    return {"temp_c": najw, "dlawienie": dlawienie, "strefa": strefa,
            "cpu_proc": int(round(cpu)) if isinstance(cpu, (int, float)) else None}


def _czytnik_powershell():
    """Ukryte wywolanie PowerShell (bez okna, bez administratora). Zwraca slownik z parsuj_cim."""
    r = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", POLECENIE_CIM],
        capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
        creationflags=NO_WINDOW, timeout=TERMIKA_TIMEOUT_S,
    )
    if r.returncode != 0:
        raise OSError(f"powershell kod {r.returncode}: {(r.stderr or r.stdout or '').strip()[:200]}")
    return parsuj_cim(r.stdout)


CZYTNIK_TEMPERATURY = _czytnik_powershell     # testy podmieniaja (zero prawdziwych wywolan)


def odczytaj_termike(korzen, teraz=None, czytnik=None):
    """Pomiar {temp_c, dlawienie, cpu_proc, strefa, blad, ts}; pamiec podreczna 30 s w _logi/termika.json.
    Blad odczytu: temp_c None i pole blad (bezpiecznik nie dziala) oraz jedno ostrzezenie w wiadra.log."""
    teraz = time.time() if teraz is None else float(teraz)
    stary = _json(plik_termiki(korzen))
    ts = _czas_na_ts(stary.get("ts"))
    if ts is not None and 0 <= teraz - ts < TERMIKA_WAZNOSC_S:
        return stary
    try:
        dane = (czytnik or CZYTNIK_TEMPERATURY)()
        if not isinstance(dane, dict) or not isinstance(dane.get("temp_c"), (int, float)):
            raise ValueError("brak temperatury w odczycie")
        pomiar = {"temp_c": float(dane["temp_c"]), "dlawienie": bool(dane.get("dlawienie")),
                  "cpu_proc": dane.get("cpu_proc"), "strefa": dane.get("strefa"), "blad": None, "ts": teraz}
    except Exception as e:      # noqa: BLE001 - kazdy blad odczytu = brak bezpiecznika, kolejka idzie dalej
        pomiar = {"temp_c": None, "dlawienie": False, "cpu_proc": None, "strefa": None,
                  "blad": f"{type(e).__name__}: {e}"[:200], "ts": teraz}
        loguj(korzen, f"ostrzezenie: blad odczytu temperatury ({pomiar['blad']}); bezpiecznik termiczny nie dziala",
              teraz)
    try:
        plik_termiki(korzen).parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik_termiki(korzen), pomiar)
    except OSError:
        pass
    return pomiar


def ostatni_pomiar(korzen):
    """Ostatni zapisany pomiar (bez nowego odczytu) albo None."""
    d = _json(plik_termiki(korzen))
    return d or None


def czy_goraco(pomiar, cfg):
    """True, gdy bezpiecznik dziala: wlaczony, odczyt poprawny i temp >= prog albo dlawienie."""
    ter = (cfg or DOMYSLNE)["termika"]
    if not ter.get("wlaczona") or not isinstance(pomiar, dict) or pomiar.get("temp_c") is None:
        return False
    return pomiar["temp_c"] >= ter["prog_c"] or bool(pomiar.get("dlawienie"))


def czekaj_na_chlodzenie(korzen, cfg, kto, wypisz=None, spij=time.sleep, zegar=time.time,
                         max_s=TERMIKA_CZEKAJ_S, co_s=CO_ILE_S, przy_czekaniu=None):
    """Start pracy lokalnej czeka, az temperatura spadnie ponizej progu i minie dlawienie (co 30 s, najdluzej
    20 min, potem rusza mimo to z wpisem w logu). Blad odczytu nie blokuje. Zwraca ostatni pomiar."""
    cfg = cfg or konfiguracja()
    start = zegar()
    wypisano = False
    while True:
        teraz = zegar()
        pomiar = odczytaj_termike(korzen, teraz=teraz)
        if not czy_goraco(pomiar, cfg):
            if wypisano:
                loguj(korzen, f"{kto}: temperatura {pomiar.get('temp_c')} C, start po {int(teraz - start)} s", teraz)
            return pomiar
        powod = f"temperatura {pomiar['temp_c']:.0f} C (prog {cfg['termika']['prog_c']:.0f} C)" + (
            ", dlawienie" if pomiar.get("dlawienie") else "")
        if teraz - start >= max_s:
            tekst = f"{kto}: rusza mimo bezpiecznika po {int(max_s // 60)} min ({powod})"
            loguj(korzen, tekst, teraz)
            if wypisz:
                wypisz(f"kolejka: {tekst}")
            return pomiar
        if not wypisano:
            tekst = f"{kto}: czeka na spadek temperatury, {powod}; najdluzej {int(max_s // 60)} min"
            loguj(korzen, tekst, teraz)
            if wypisz:
                wypisz(f"kolejka: {tekst}")
            wypisano = True
        if przy_czekaniu:
            przy_czekaniu()
        spij(co_s)


def czekaj_na_miejsce_lokalne(korzen, cfg_wyk, kto, wypisz=None, spij=time.sleep, zegar=time.time,
                              max_s=BRAMKA_CZEKAJ_S, co_s=CO_ILE_S, przy_czekaniu=None):
    """Bramka czeka na miejsce pracy lokalnej (lokalne.max_razem), najdluzej 60 min, potem rusza z wpisem w logu.
    Podczas czekania utrzymuje _logi/bramka_czeka.json (bramka nie liczy sie wtedy do pracy lokalnej)."""
    cfg = konfiguracja(cfg_wyk)
    start = zegar()
    wypisano = False
    try:
        while True:
            teraz = zegar()
            w_toku = [w for w in paczki_w_toku(korzen, teraz).values()
                      if w["lokalna"] and w["wykonawca"] in ("subskrypcja", "api")]
            if len(w_toku) < cfg["lokalne"]["max_razem"]:
                if wypisano:
                    loguj(korzen, f"{kto}: miejsce pracy lokalnej wolne po {int(teraz - start)} s", teraz)
                return True
            if teraz - start >= max_s:
                loguj(korzen, f"{kto}: rusza mimo braku miejsca pracy lokalnej po {int(max_s // 60)} min "
                              f"({len(w_toku)}/{cfg['lokalne']['max_razem']})", teraz)
                return False
            if not wypisano:
                tekst = (f"{kto}: czeka na miejsce pracy lokalnej ({len(w_toku)}/{cfg['lokalne']['max_razem']}); "
                         f"najdluzej {int(max_s // 60)} min")
                loguj(korzen, tekst, teraz)
                if wypisz:
                    wypisz(tekst)
                wypisano = True
            oznacz_bramka_czeka(korzen, kto, teraz)
            if przy_czekaniu:
                przy_czekaniu()
            spij(co_s)
    finally:
        usun_bramka_czeka(korzen)


def oznacz_bramka_czeka(korzen, kto, teraz=None):
    """Znacznik _logi/bramka_czeka.json: bramka czeka (miejsce pracy lokalnej albo bezpiecznik)."""
    teraz = time.time() if teraz is None else float(teraz)
    try:
        plik_bramka_czeka(korzen).parent.mkdir(parents=True, exist_ok=True)
        eksport.zapisz_json(plik_bramka_czeka(korzen), {"ts": teraz, "kto": kto, "pid": os.getpid()})
    except OSError:
        pass


def usun_bramka_czeka(korzen):
    try:
        if _json(plik_bramka_czeka(korzen)).get("pid") == os.getpid():
            plik_bramka_czeka(korzen).unlink()
    except OSError:
        pass


# ---------- wydruk ----------

def _temp_txt(stan):
    ter = stan["termika"]
    p = ter.get("pomiar")
    if not isinstance(p, dict) or p.get("temp_c") is None:
        return "temp ?"
    return f"temp {p['temp_c']:.0f} C" + (" (bezpiecznik)" if ter.get("bezpiecznik") else "")


def _czesc_linii(w):
    if not w["wlaczony"]:
        return f"{w['etykieta']} wylaczony"
    txt = f"{w['etykieta']} {w['w_toku']}/{w['pojemnosc']}"
    uw = []
    if w["nazwa"] == "antigravity":
        if not w["puls"]:
            uw.append("nie odbiera")
        if w.get("pule_do"):
            uw.append(f"pule wyczerpane do {datetime.fromtimestamp(w['pule_do']):%H:%M}")
        if w["w_toku"] > 0:
            uw.append(f"nastepne miejsce za {_min_txt(w['nastepne_s'])}")
    elif w["nazwa"] == "subskrypcja" and w.get("blokada_do"):
        uw.append(f"blokada do {datetime.fromtimestamp(w['blokada_do']):%H:%M}")
    if w["nazwa"] == "api":
        uw.append(f"dzis {w['wydane']:.2f} z {w['limit_usd']:g} USD")
    return txt + (f" ({', '.join(uw)})" if uw else "")


def linia_stanu(stan, cel=None):
    """Jedna linia: kolejka: Antigravity 2/6 (...), subskrypcja A 1/2, API 0/2 (...), temp 82 C; paczka -> X."""
    czesci = [_czesc_linii(stan["wykonawcy"][n]) for n in ("antigravity", "subskrypcja", "api")]
    linia = "kolejka: " + ", ".join(czesci) + f", {_temp_txt(stan)}"
    if cel:
        linia += f"; paczka -> {cel}"
    return linia


def tabela_stanu(stan):
    """Krotka tabela (do 12 wierszy) dla zlec.py --stan, przelacznik.py status i uzycie.py."""
    linie = [f"{'wykonawca':<15} {'wlaczony':<8} {'w toku':<7} {'wolne':<5} {'nastepne miejsce':<26} czeka"]
    kol = [n for n in stan.get("kolejnosc") or [] if n in stan["wykonawcy"]]
    kol += [n for n in ("antigravity", "subskrypcja", "api") if n not in kol]
    for n in kol:
        w = stan["wykonawcy"][n]
        if not w["wlaczony"]:
            nast = "-"
        elif w["ma_miejsce"]:
            nast = "teraz"
        elif w.get("za_s") is not None:
            nast = f"za ok. {_min_txt(w['za_s'])} ({w['powod']})"
        elif w.get("dostepny"):
            nast = f"po paczce w toku ({w['powod']})"
        else:
            nast = w.get("powod") or "-"
        linie.append(f"{w['etykieta']:<15} {'tak' if w['wlaczony'] else 'nie':<8} "
                     f"{w['w_toku']}/{w['pojemnosc']:<5} {w['wolne']:<5} {nast[:26]:<26} {w['czeka']}")
    api = stan["wykonawcy"]["api"]
    lok = stan["lokalne"]
    linie.append(f"API dzis: {api['wydane']:.2f} z {api['limit_usd']:g} USD (+{REZERWA_API_USD:g} USD rezerwy "
                 f"na paczke w toku)")
    linie.append(f"praca lokalna: {lok['w_toku']}/{lok['max']}" + (" (w tym bramka)" if lok["bramka"] else "")
                 + f"; czeka na miejsce (zlec.py): {stan['czekajace']}")
    ter = stan["termika"]
    p = ter.get("pomiar") if isinstance(ter.get("pomiar"), dict) else {}
    if p.get("temp_c") is None:
        t_txt = "temperatura: brak odczytu" + (f" ({p['blad'][:60]})" if p.get("blad") else "")
    else:
        t_txt = f"temperatura: {p['temp_c']:.0f} C (prog {ter['prog_c']:g} C)" + (
            ", dlawienie" if p.get("dlawienie") else "")
    bezp = "wylaczony" if not ter["wlaczona"] else ("DZIALA (start lokalny czeka)" if ter["bezpiecznik"] else "nie")
    linie.append(f"{t_txt}; bezpiecznik: {bezp}")
    return "\n".join(linie)
