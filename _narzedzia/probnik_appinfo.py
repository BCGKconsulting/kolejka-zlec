"""Probnik procesow wokol zabicia uslugi Windows Appinfo przez Bitdefender. Tylko odczyt.

Co 1 s zapisuje do bufora w pamieci (ostatnie 180 s) nowe procesy w systemie: czas, PID, PID rodzica, nazwa,
wiersz polecen (do 300 znakow) i nazwa rodzica. Zdarzenie = zmiana PID-u procesu uslugi Appinfo (z dzialajacego
PID-u na inny albo na 0, czyli zniknieciu). Po zdarzeniu czeka 10 s i zapisuje bufor do
_logi/appinfo_<data>_<czas>.json razem z czasem zdarzenia i liniami `rozmowa wyzwolona` z
_logi/relay_agent_*.log z 2 minut przed zdarzeniem. Potem pracuje dalej.

Uzycie (reczne, bez okna, bez administratora):
    pythonw -I probnik_appinfo.py --godzin 72
    pythonw -I probnik_appinfo.py --stop
Plik PID: _logi/probnik_appinfo.pid (druga kopia sie nie uruchomi). Log probnika: _logi/probnik_appinfo.log.

Odczyt (sama biblioteka standardowa, ctypes): lista procesow z CreateToolhelp32Snapshot (PID, PID rodzica, nazwa),
wiersz polecen nowego procesu z jego PEB (NtQueryInformationProcess + ReadProcessMemory; dziala dla procesow tego
samego uzytkownika, bez administratora), a dla procesow, ktorych PEB jest niedostepny, jedno zbiorcze zapytanie
Get-CimInstance Win32_Process w osobnym watku, najwyzej co 5 s. PID uslugi: QueryServiceStatusEx (SCM), bez
uruchamiania sc.exe. Niczego nie zmienia w systemie i nie dotyka Bitdefendera.
"""
import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ustawienia  # noqa: E402

KORZEN = ustawienia.KORZEN
BUFOR_S = 180                  # okno procesow w zrzucie: tyle sekund przed zdarzeniem
OPOZNIENIE_S = 10              # po zdarzeniu probnik czeka tyle sekund i dopiero zapisuje zrzut
RELAY_OKNO_S = 120             # linie relaya z takiego okna przed zdarzeniem
WIERSZ_MAX = 300               # dlugosc zapisanego wiersza polecen
CO_S = 1.0                     # okres probkowania
CIM_CO_S = 5.0                 # najrzadziej co tyle zbiorcze zapytanie CIM o wiersze polecen
CIM_MAX_PID = 40               # najwyzej tyle PID-ow w jednym zapytaniu CIM
NAZWA_USLUGI = "Appinfo"
RELAY_FRAZA = "rozmowa wyzwolona"
RELAY_OGON_B = 256 * 1024      # z kazdego logu relaya czytamy tylko koncowke
RE_CZAS_LOGU = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="milliseconds")


def wypisz(tekst):
    try:
        if sys.stdout is not None:
            print(tekst, flush=True)
    except Exception:
        pass


def log(korzen, tekst):
    try:
        (Path(korzen) / "_logi").mkdir(parents=True, exist_ok=True)
        with open(Path(korzen) / "_logi" / "probnik_appinfo.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {tekst}\n")
    except OSError:
        pass


# ---------------------------------------------------------------- odczyt systemu (ctypes, Windows)

_API = {}


def _api():
    """Biblioteki Windows z prototypami funkcji (tworzone przy pierwszym uzyciu, tylko Windows)."""
    if _API:
        return _API
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    class SERVICE_STATUS_PROCESS(ctypes.Structure):
        _fields_ = [(n, wintypes.DWORD) for n in (
            "dwServiceType", "dwCurrentState", "dwControlsAccepted", "dwWin32ExitCode",
            "dwServiceSpecificExitCode", "dwCheckPoint", "dwWaitHint", "dwProcessId", "dwServiceFlags")]

    class PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [("Reserved1", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
                    ("Reserved2", ctypes.c_void_p * 2), ("UniqueProcessId", ctypes.c_void_p),
                    ("Reserved3", ctypes.c_void_p)]

    H, V, D = wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD
    k32.CreateToolhelp32Snapshot.argtypes, k32.CreateToolhelp32Snapshot.restype = [D, D], H
    k32.Process32FirstW.argtypes, k32.Process32FirstW.restype = [H, V], wintypes.BOOL
    k32.Process32NextW.argtypes, k32.Process32NextW.restype = [H, V], wintypes.BOOL
    k32.CloseHandle.argtypes, k32.CloseHandle.restype = [H], wintypes.BOOL
    k32.OpenProcess.argtypes, k32.OpenProcess.restype = [D, wintypes.BOOL, D], H
    k32.ReadProcessMemory.argtypes = [H, V, V, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.ReadProcessMemory.restype = wintypes.BOOL
    ntdll.NtQueryInformationProcess.argtypes = [H, ctypes.c_ulong, V, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    adv.OpenSCManagerW.argtypes, adv.OpenSCManagerW.restype = [wintypes.LPCWSTR, wintypes.LPCWSTR, D], H
    adv.OpenServiceW.argtypes, adv.OpenServiceW.restype = [H, wintypes.LPCWSTR, D], H
    adv.QueryServiceStatusEx.argtypes = [H, ctypes.c_int, V, D, ctypes.POINTER(D)]
    adv.QueryServiceStatusEx.restype = wintypes.BOOL
    adv.CloseServiceHandle.argtypes, adv.CloseServiceHandle.restype = [H], wintypes.BOOL
    _API.update(k32=k32, adv=adv, ntdll=ntdll, PE=PROCESSENTRY32W, SSP=SERVICE_STATUS_PROCESS,
                PBI=PROCESS_BASIC_INFORMATION)
    return _API


def lista_procesow():
    """{pid: (pid_rodzica, nazwa)} z migawki procesow (CreateToolhelp32Snapshot); None przy bledzie."""
    api = _api()
    k32 = api["k32"]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)                  # TH32CS_SNAPPROCESS
    if snap is None or snap == ctypes.c_void_p(-1).value:
        return None
    try:
        wpis = api["PE"]()
        wpis.dwSize = ctypes.sizeof(wpis)
        wynik = {}
        ok = k32.Process32FirstW(snap, ctypes.byref(wpis))
        while ok:
            wynik[int(wpis.th32ProcessID)] = (int(wpis.th32ParentProcessID), wpis.szExeFile)
            ok = k32.Process32NextW(snap, ctypes.byref(wpis))
        return wynik
    finally:
        k32.CloseHandle(snap)


def pid_uslugi(nazwa=NAZWA_USLUGI):
    """PID procesu uslugi (0 = usluga zatrzymana) albo None, gdy nie udalo sie odczytac (QueryServiceStatusEx)."""
    api = _api()
    adv = api["adv"]
    scm = adv.OpenSCManagerW(None, None, 0x0001)                 # SC_MANAGER_CONNECT
    if not scm:
        return None
    try:
        usl = adv.OpenServiceW(scm, nazwa, 0x0004)               # SERVICE_QUERY_STATUS
        if not usl:
            return None
        try:
            st = api["SSP"]()
            potrzeba = ctypes.wintypes.DWORD()
            if not adv.QueryServiceStatusEx(usl, 0, ctypes.byref(st), ctypes.sizeof(st), ctypes.byref(potrzeba)):
                return None                                      # SC_STATUS_PROCESS_INFO = 0
            return int(st.dwProcessId)
        finally:
            adv.CloseServiceHandle(usl)
    finally:
        adv.CloseServiceHandle(scm)


def _czytaj_pamiec(api, uchwyt, adres, rozmiar):
    bufor = ctypes.create_string_buffer(rozmiar)
    wczytano = ctypes.c_size_t(0)
    if not api["k32"].ReadProcessMemory(uchwyt, ctypes.c_void_p(adres), bufor, rozmiar, ctypes.byref(wczytano)):
        return None
    return bufor.raw[:wczytano.value]


def wiersz_polecen_peb(pid):
    """Wiersz polecen procesu z jego PEB (64-bitowy Python, ten sam uzytkownik); None, gdy niedostepny."""
    if sys.maxsize <= 2 ** 32:
        return None
    api = _api()
    k32 = api["k32"]
    uchwyt = k32.OpenProcess(0x1000 | 0x0010, False, pid)       # QUERY_LIMITED_INFORMATION | VM_READ
    if not uchwyt:
        return None
    try:
        pbi = api["PBI"]()
        zwrot = ctypes.c_ulong(0)
        if api["ntdll"].NtQueryInformationProcess(uchwyt, 0, ctypes.byref(pbi), ctypes.sizeof(pbi),
                                                  ctypes.byref(zwrot)) != 0 or not pbi.PebBaseAddress:
            return None
        surowy = _czytaj_pamiec(api, uchwyt, pbi.PebBaseAddress + 0x20, 8)           # PEB.ProcessParameters
        if not surowy or len(surowy) < 8:
            return None
        params = int.from_bytes(surowy, "little")
        us = _czytaj_pamiec(api, uchwyt, params + 0x70, 16)                           # CommandLine (UNICODE_STRING)
        if not us or len(us) < 16:
            return None
        dlugosc = int.from_bytes(us[0:2], "little")
        bufor = int.from_bytes(us[8:16], "little")
        if not dlugosc or not bufor:
            return ""
        tresc = _czytaj_pamiec(api, uchwyt, bufor, min(dlugosc, WIERSZ_MAX * 2))
        return tresc.decode("utf-16-le", errors="replace") if tresc is not None else None
    finally:
        k32.CloseHandle(uchwyt)


def wiersze_polecen_cim(pidy):
    """{pid: wiersz polecen} jednym zapytaniem Get-CimInstance (bez administratora); {} przy bledzie."""
    pidy = [int(p) for p in pidy][:CIM_MAX_PID]
    if not pidy:
        return {}
    filtr = " or ".join(f"ProcessId={p}" for p in pidy)
    polecenie = (f"Get-CimInstance Win32_Process -Filter '{filtr}' | Select-Object ProcessId,CommandLine "
                 f"| ConvertTo-Json -Compress")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", polecenie],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                           creationflags=NO_WINDOW)
        dane = json.loads(r.stdout) if r.stdout.strip() else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    if isinstance(dane, dict):
        dane = [dane]
    return {int(w["ProcessId"]): w.get("CommandLine") or "" for w in dane
            if isinstance(w, dict) and isinstance(w.get("ProcessId"), int)}


def zyje_probnik(pid):
    """True, gdy proces o tym PID-zie istnieje i jest interpreterem Pythona (ochrona przed ponownie uzytym PID-em)."""
    try:
        lista = lista_procesow() or {}
    except Exception:
        return False
    wpis = lista.get(pid)
    return bool(wpis and wpis[1].lower() in ("python.exe", "pythonw.exe"))


# ---------------------------------------------------------------- logika probnika

class Probnik:
    """Bufor nowych procesow i wykrywanie zdarzenia Appinfo; zrodla danych sa wstrzykiwane (atrapy w testach)."""

    def __init__(self, korzen, lista=lista_procesow, pid_usl=pid_uslugi, wiersz=wiersz_polecen_peb,
                 cim=wiersze_polecen_cim, zegar=time.time, wlasny_pid=None, watek_cim=True):
        self.korzen = Path(korzen)
        self.lista, self.pid_usl, self.wiersz, self.cim, self.zegar = lista, pid_usl, wiersz, cim, zegar
        self.wlasny_pid = os.getpid() if wlasny_pid is None else wlasny_pid
        self.watek_cim = watek_cim
        self.bufor = deque()
        self.znane = None                  # klucze (pid, ppid, nazwa) z poprzedniej migawki; None = jeszcze nie bylo
        self.nazwy = {}                    # pid -> nazwa (do nazwy rodzica takze po jego zakonczeniu)
        self.moje = set()                  # PID-y potomkow samego probnika (np. powershell z CIM): pomijane
        self.pid_poprzedni = None
        self.zdarzenie = None
        self.cim_ostatnie = 0.0
        self.cim_watek = None

    # --- jeden obrot petli
    def krok(self):
        t = self.zegar()
        lista = self.lista()
        if lista is not None:
            self._nowe_procesy(t, lista)
        self._sprawdz_usluge(t)
        self._przytnij(t)
        self._uzupelnij_cim(t)
        if self.zdarzenie and t >= self.zdarzenie["zrzut_o"]:
            self._zapisz_zrzut(t)
            self.zdarzenie = None

    def _nowe_procesy(self, t, lista):
        klucze = {(pid, ppid, nazwa) for pid, (ppid, nazwa) in lista.items()}
        for pid, (_ppid, nazwa) in lista.items():
            self.nazwy[pid] = nazwa
        if len(self.nazwy) > 5000:
            self.nazwy = {pid: lista[pid][1] for pid in lista}
        if self.znane is not None:
            for pid, ppid, nazwa in sorted(klucze - self.znane):
                if ppid == self.wlasny_pid or ppid in self.moje:
                    self.moje.add(pid)
                    continue
                wiersz = self.wiersz(pid)
                self.bufor.append({
                    "czas": _iso(t), "ts": t, "pid": pid, "ppid": ppid, "nazwa": nazwa,
                    "rodzic_nazwa": self.nazwy.get(ppid), "wiersz": (wiersz or "")[:WIERSZ_MAX],
                    "wiersz_zrodlo": "peb" if wiersz is not None else "brak"})
        self.znane = klucze
        self.moje &= set(lista)

    def _sprawdz_usluge(self, t):
        pid = self.pid_usl()
        if pid is None:
            return                                        # odczyt sie nie udal: to nie jest zniknieie uslugi
        przed = self.pid_poprzedni
        self.pid_poprzedni = pid
        if przed and pid != przed and self.zdarzenie is None:
            self.zdarzenie = {"ts": t, "pid_przed": przed, "pid_po": pid, "zrzut_o": t + OPOZNIENIE_S}
            log(self.korzen, f"zdarzenie: PID uslugi {NAZWA_USLUGI} {przed} -> {pid}; zrzut za {OPOZNIENIE_S} s")

    def _przytnij(self, t):
        # bufor trzyma BUFOR_S + OPOZNIENIE_S: zrzut powstaje OPOZNIENIE_S po zdarzeniu, a obejmuje BUFOR_S przed nim
        while self.bufor and self.bufor[0]["ts"] < t - BUFOR_S - OPOZNIENIE_S:
            self.bufor.popleft()

    # --- wiersze polecen niedostepne z PEB: zbiorczo przez CIM, w watku
    def _uzupelnij_cim(self, t):
        if self.cim is None or (self.cim_watek is not None and self.cim_watek.is_alive()):
            return
        if t - self.cim_ostatnie < CIM_CO_S:
            return
        oczekujace = [e for e in self.bufor if e["wiersz_zrodlo"] == "brak"][:CIM_MAX_PID]
        if not oczekujace:
            return
        self.cim_ostatnie = t
        for e in oczekujace:
            e["wiersz_zrodlo"] = "cim_proba"
        if self.watek_cim:
            self.cim_watek = threading.Thread(target=self.uzupelnij_z_cim, args=(oczekujace,), daemon=True)
            self.cim_watek.start()
        else:
            self.uzupelnij_z_cim(oczekujace)

    def uzupelnij_z_cim(self, wpisy):
        wyniki = self.cim([e["pid"] for e in wpisy])
        for e in wpisy:
            if e["pid"] in wyniki:
                e["wiersz"], e["wiersz_zrodlo"] = wyniki[e["pid"]][:WIERSZ_MAX], "cim"
            else:                                             # koniec prob: proces zniknal albo wymaga administratora
                e["wiersz_zrodlo"] = "niedostepny"

    # --- zrzut
    def linie_relaya(self, od_ts, do_ts):
        """Linie `rozmowa wyzwolona` z _logi/relay_agent_*.log z przedzialu [od_ts, do_ts] (po czasie z linii)."""
        wynik = []
        for plik in sorted((self.korzen / "_logi").glob("relay_agent_*.log")):
            try:
                with open(plik, "rb") as f:
                    f.seek(0, os.SEEK_END)
                    f.seek(max(0, f.tell() - RELAY_OGON_B))
                    tekst = f.read().decode("utf-8", errors="replace")
            except OSError:
                continue
            for linia in tekst.splitlines():
                m = RE_CZAS_LOGU.match(linia)
                if RELAY_FRAZA not in linia or not m:
                    continue
                try:
                    ts = datetime.fromisoformat(m.group(1)).timestamp()
                except ValueError:
                    continue
                if od_ts <= ts <= do_ts:
                    wynik.append((ts, {"plik": plik.name, "linia": linia.strip()}))
        return [w for _, w in sorted(wynik, key=lambda x: x[0])]

    def _zapisz_zrzut(self, t):
        ev = self.zdarzenie
        od = ev["ts"] - BUFOR_S
        dane = {
            "czas_zdarzenia": _iso(ev["ts"]), "czas_zrzutu": _iso(t),
            "usluga": NAZWA_USLUGI, "pid_przed": ev["pid_przed"], "pid_po": ev["pid_po"],
            "uwaga": "pid_po 0 = usluga zatrzymana; ten sam zapis daje tez zatrzymanie uslugi przez SCM",
            "okno_procesow_s": BUFOR_S, "po_zdarzeniu_s": OPOZNIENIE_S, "probkowanie_s": CO_S,
            "procesy": [e for e in self.bufor if e["ts"] >= od],
            "relay_rozmowy_wyzwolone": self.linie_relaya(ev["ts"] - RELAY_OKNO_S, t),
        }
        dt = datetime.fromtimestamp(ev["ts"])
        katalog = self.korzen / "_logi"
        katalog.mkdir(parents=True, exist_ok=True)
        cel = katalog / f"appinfo_{dt:%Y-%m-%d}_{dt:%H%M%S}.json"
        nr = 1
        while cel.exists():
            cel = katalog / f"appinfo_{dt:%Y-%m-%d}_{dt:%H%M%S}_{nr}.json"
            nr += 1
        tmp = cel.with_name(cel.name + ".tmp")
        tmp.write_text(json.dumps(dane, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, cel)
        log(self.korzen, f"zapisano zrzut {cel.name}: {len(dane['procesy'])} procesow, "
                         f"{len(dane['relay_rozmowy_wyzwolone'])} linii relaya")
        return cel


# ---------------------------------------------------------------- plik PID, stop, petla

def plik_pid(korzen):
    return Path(korzen) / "_logi" / "probnik_appinfo.pid"


def plik_stop(korzen):
    return Path(korzen) / "_logi" / "probnik_appinfo.stop"


def _pid_z_pliku(korzen):
    try:
        return int(plik_pid(korzen).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def zatrzymaj(korzen, czekaj_s=10.0, zyje=None, spij=time.sleep):
    """--stop: zglasza koniec przez plik _logi/probnik_appinfo.stop i czeka, az probnik zniknie. Kod 0 = zatrzymany
    albo nie dzialal, 1 = nie zatrzymal sie w czasie czekaj_s."""
    zyje = zyje or zyje_probnik
    pid = _pid_z_pliku(korzen)
    if pid is None:
        wypisz("probnik nie dziala (brak pliku PID)")
        return 0
    if not zyje(pid):
        try:
            plik_pid(korzen).unlink()
        except OSError:
            pass
        wypisz(f"probnik nie dziala (nieaktualny plik PID {pid}, usunieto)")
        return 0
    plik_stop(korzen).write_text(datetime.now().isoformat(timespec="seconds") + "\n", encoding="utf-8")
    koniec = time.monotonic() + czekaj_s
    while time.monotonic() < koniec:
        if not plik_pid(korzen).exists() or not zyje(pid):
            wypisz(f"probnik (PID {pid}) zatrzymany")
            return 0
        spij(0.2)
    wypisz(f"probnik (PID {pid}) nie zatrzymal sie w {czekaj_s:.0f} s; plik stop zostaje")
    return 1


def uruchom(korzen, godzin, co=CO_S, probnik=None, zyje=None, spij=time.sleep, maks_krokow=None):
    """Glowna petla. Kod 0 = praca do konca czasu albo do --stop, 1 = juz dziala inny probnik."""
    korzen = Path(korzen)
    zyje = zyje or zyje_probnik
    stary = _pid_z_pliku(korzen)
    if stary is not None and stary != os.getpid() and zyje(stary):
        wypisz(f"probnik juz dziala (PID {stary})")
        return 1
    (korzen / "_logi").mkdir(parents=True, exist_ok=True)
    plik_pid(korzen).write_text(str(os.getpid()), encoding="utf-8")
    try:
        plik_stop(korzen).unlink()
    except OSError:
        pass
    probnik = probnik or Probnik(korzen)
    log(korzen, f"start probnika (PID {os.getpid()}), {godzin} h, co {co} s")
    koniec = time.monotonic() + godzin * 3600
    nastepny, kroki = time.monotonic(), 0
    try:
        while time.monotonic() < koniec and not plik_stop(korzen).exists():
            try:
                probnik.krok()
            except Exception as e:                         # jeden zly obrot nie moze zakonczyc obserwacji
                log(korzen, f"blad kroku: {type(e).__name__}: {e}")
            kroki += 1
            if maks_krokow is not None and kroki >= maks_krokow:
                break
            nastepny += co
            spij(max(0.0, nastepny - time.monotonic()))
    finally:
        if _pid_z_pliku(korzen) == os.getpid():
            try:
                plik_pid(korzen).unlink()
            except OSError:
                pass
        try:
            plik_stop(korzen).unlink()
        except OSError:
            pass
        log(korzen, "koniec probnika")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Probnik procesow wokol zabicia uslugi Appinfo (tylko odczyt).")
    ap.add_argument("--godzin", type=float, default=72, help="jak dlugo pracowac (domyslnie 72)")
    ap.add_argument("--stop", action="store_true", help="zatrzymaj dzialajacy probnik")
    ap.add_argument("--co", type=float, default=CO_S, help="okres probkowania w sekundach (domyslnie 1)")
    ap.add_argument("--korzen", default=str(KORZEN), help="korzen _gemini_lane (domyslnie produkcyjny)")
    a = ap.parse_args(argv)
    if a.godzin <= 0 or a.co <= 0:
        wypisz("--godzin i --co musza byc dodatnie")
        return 2
    if a.stop:
        return zatrzymaj(a.korzen)
    return uruchom(a.korzen, a.godzin, co=a.co)


if __name__ == "__main__":
    sys.exit(main())
