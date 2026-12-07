"""Budzik agenta: czeka w tle na wynik paczki i konczy sie, gdy wynik jest gotowy.

Agent uruchamia to polecenie w tle zaraz po postawieniu pliku GOTOWA. Czekanie nie zuzywa tokenow:
to zwykly proces na laptopie. Gdy sie skonczy, aplikacja Claude sama wznawia czat agenta, a ostatnie linie
wyjscia mowia, co przyszlo.

Uzycie: python -I czekaj.py agent_00NN <ID paczki> [--timeout-min 240]
Kody: 0 wynik gotowy, 2 zle wywolanie, 3 uplynal czas oczekiwania, 4 kolejka nie odbiera (Antigravity nie dziala),
      5 wyczerpane limity Antigravity (obie pule).

Co robi po drodze (bez modelu):
- gdy pojawi sie DONE.json w pasie z bramka, od razu uruchamia automat odbioru (nie czeka na relay);
- gdy jest AUTO.json (albo pas nie ma bramki), uruchamia odbior.py dla pasa (opcjonalny zaczep notatek);
- zostawia w folderze wyniku znacznik POWIADOMIONY, zeby czytnik _nowe.json nie zglaszal wyniku drugi raz;
- pilnuje paczki znacznikiem input/<ID>/CZEKAJACY (PID): relay nie przekazuje jej wtedy sam;
- po limicie rada "zrob sam" tylko wtedy, gdy paczki nie przejmie zaden wykonawca z kolejki.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ustawienia  # noqa: E402
import eksport  # noqa: E402
import pauza  # noqa: E402
import wiadra  # noqa: E402

KORZEN = ustawienia.KORZEN
PASY = None                        # None: <KORZEN>/_narzedzia/pasy.json (testy podmieniaja)
CO_ILE_S = 5
AUTO_CZEKAJ_S = 45 * 60            # jak w odbior.py: po tym czasie nie czekamy juz na AUTO.json
AUTO_TRWA_MAX_S = 90 * 60
PULS_MAX_S = 180                   # znak zycia starszy niz 3 min albo brak pliku = kolejka nie zyje
BRAK_PULSU_PROB = 24               # tyle kolejnych obrotow z martwa kolejka konczy czekanie (~2 min przy 5 s)
RE_MODEL = re.compile(r"\*\*Model:\*\*\s*`?(?:gemini-4-)?([a-z]+(?:-[a-z]+)?)", re.I)
RE_TYP = re.compile(r"\*\*Typ:\*\*\s*`?([a-z]+)", re.I)


def _json(plik):
    try:
        d = json.loads(Path(plik).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _pythonw():
    exe = Path(sys.executable)
    return str(exe.parent / "pythonw.exe") if (exe.parent / "pythonw.exe").is_file() else str(exe)


def znajdz_wynik(pas_dir, id_):
    out = Path(pas_dir) / "output"
    if not out.is_dir():
        return None
    kandydaci = sorted(d for d in out.glob(id_ + "_*") if d.is_dir())
    return kandydaci[-1] if kandydaci else None


def kolejka_zyje(pas_dir, teraz=None):
    plik = Path(pas_dir) / "relay.puls"
    try:
        if not plik.is_file():
            return False
        wiek = (time.time() if teraz is None else teraz) - plik.stat().st_mtime
    except OSError:
        return False
    return wiek < PULS_MAX_S


def ostatni_puls(pas_dir):
    try:
        linie = (Path(pas_dir) / "relay.puls").read_text(encoding="utf-8-sig").strip().splitlines()
        return linie[0].strip() if linie else "brak"
    except OSError:
        return "brak"


def wypisz_brak_kolejki(agent, id_, pas_dir):
    puls = ostatni_puls(pas_dir)
    eksport.wypisz(
        f"KOLEJKA NIE ODBIERA: Antigravity nie dziala albo automat pasu {agent} jest wylaczony "
        f"(ostatni znak zycia: {puls})."
    )
    eksport.wypisz(f"Paczka {id_} zostaje w kolejce i ruszy sama po uruchomieniu Antigravity.")
    eksport.wypisz(
        "Uruchom aplikacje Antigravity (relay dziala w jej sidecarze). Wynik trafi wtedy do _nowe.json; "
        "mozesz tez ponownie uruchomic czekaj.py."
    )


def _pula_modelu(model):
    m = str(model or "").lower()
    return "claude" if m.startswith(("claude-", "sonnet", "opus")) else "gemini"


def _pula_z_paczki(pas_dir, id_, pas=None, cfg=None):
    """Pula wynikajaca z pola Model w PACZKA.md albo model_domyslny z pasy.json (brak danych -> None)."""
    pas_dir = Path(pas_dir)
    tekst = None
    for sciezka in (pas_dir / "input" / id_ / "PACZKA.md", pas_dir / "input" / "_archiwum" / id_ / "PACZKA.md"):
        try:
            tekst = sciezka.read_text(encoding="utf-8-sig")
            break
        except OSError:
            continue
    if tekst is not None:
        m = RE_MODEL.search(tekst)
        if m:
            return _pula_modelu(m.group(1))
    mapa = {}
    for zrodlo in (cfg.get("model_domyslny") if isinstance(cfg, dict) else None,
                   pas.get("model_domyslny") if isinstance(pas, dict) else None):
        if isinstance(zrodlo, dict):
            for k, v in zrodlo.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    mapa[k.strip().lower()] = v.strip()
    if mapa:
        m_typ = RE_TYP.search(tekst) if tekst else None
        if m_typ:
            typ = m_typ.group(1).lower()
        else:
            typ = "kod" if (isinstance(pas, dict) and pas.get("zrodlo")) else "dokument"
        dom = mapa.get(typ)
        if dom:
            return _pula_modelu(dom)
    return None


def _model_zastepczy(pas_dir, agent, id_, wynik, done_dane, pas=None, cfg=None):
    """Zwraca model zastepczy, jesli paczka szla na puli zastepczej Antigravity, inaczej None."""
    mj = _json(wynik / "MODEL.json")
    if str(mj.get("wykonawca") or "").lower() in ("api", "subskrypcja"):
        return None
    if mj.get("zastepczy"):
        return str(mj.get("zamowiony") or done_dane.get("model") or "nieznany")
    pula_p = _pula_z_paczki(pas_dir, id_, pas=pas, cfg=cfg)
    zamowiony = mj.get("zamowiony")
    if zamowiony and pula_p and _pula_modelu(zamowiony) != pula_p:
        return str(zamowiony)
    stan = _json(Path(pas_dir) / f"relay_stan_{agent}.json")
    rozmowy = stan.get("_rozmowy") if isinstance(stan.get("_rozmowy"), dict) else {}
    ostatni = None
    for info in rozmowy.values():
        if isinstance(info, dict) and id_ in (info.get("paczki") or []) and info.get("zastepczy"):
            if ostatni is None or info.get("start", 0) >= ostatni.get("start", 0):
                ostatni = info
    if ostatni and ostatni.get("model"):
        return str(ostatni["model"])
    model_done = done_dane.get("model")
    if model_done and model_done not in ("relay", "nieznany") and pula_p and _pula_modelu(model_done) != pula_p:
        return str(model_done)
    return None


def _nazwa_modelu_wyniku(wynik, done_dane, pas_dir, agent, id_):
    """Czytelna nazwa modelu, ktory wykonal paczke (MODEL.json > DONE.json > relay_stan)."""
    mj = _json(Path(wynik) / "MODEL.json")
    uzyte = mj.get("uzyte") if isinstance(mj.get("uzyte"), dict) else {}
    for k in uzyte:
        if not str(k).startswith("_"):
            return str(k)
    if mj.get("zamowiony"):
        return str(mj["zamowiony"])
    model_done = done_dane.get("model")
    if model_done and model_done not in ("nieznany",):
        return str(model_done)
    stan = _json(Path(pas_dir) / f"relay_stan_{agent}.json")
    rozmowy = stan.get("_rozmowy") if isinstance(stan.get("_rozmowy"), dict) else {}
    for info in rozmowy.values():
        if isinstance(info, dict) and id_ in (info.get("paczki") or []) and info.get("model"):
            return str(info["model"])
    return "nieznany"


def _wypisz_wykonawce(pas_dir, agent, id_, wynik, done_dane, pas=None, cfg=None, wykonawca_info=None):
    """Wypisuje kto wykonal paczke i jakim modelem (dla API z powodem, dla Antigravity z info o zastepczym)."""
    mj = _json(Path(wynik) / "MODEL.json")
    info = wykonawca_info if isinstance(wykonawca_info, dict) else {}
    wyk = str(info.get("wykonawca") or mj.get("wykonawca") or "antigravity").strip().lower()
    if wyk == "api":
        model_txt = str(info.get("model") or mj.get("zamowiony") or _nazwa_modelu_wyniku(
            wynik, done_dane, pas_dir, agent, id_))
        powod = info.get("powod") or mj.get("powod")
        koszt = info.get("koszt_usd") if info.get("koszt_usd") is not None else mj.get("koszt_usd")
        linia = f"wykonawca: api ({model_txt})"
        if powod:
            linia += f", powod: {powod}"
        if isinstance(koszt, (int, float)):
            linia += f", koszt: {koszt:.4f} USD"
        eksport.wypisz(linia)
        return
    if wyk == "subskrypcja":
        konto = str(info.get("konto") or mj.get("konto") or "").strip()
        model_txt = str(info.get("model") or mj.get("zamowiony") or _nazwa_modelu_wyniku(
            wynik, done_dane, pas_dir, agent, id_))
        powod = info.get("powod") or mj.get("powod")
        etykieta = f"subskrypcja {konto}" if konto else "subskrypcja"
        linia = f"wykonawca: {etykieta} ({model_txt})"
        if powod:
            linia += f", powod: {powod}"
        eksport.wypisz(linia)
        return
    zastepczy = _model_zastepczy(pas_dir, agent, id_, wynik, done_dane, pas=pas, cfg=cfg)
    model_txt = _nazwa_modelu_wyniku(wynik, done_dane, pas_dir, agent, id_)
    if zastepczy:
        eksport.wypisz(f"wykonawca: antigravity ({model_txt}, model zastepczy)")
        eksport.wypisz(f"uwaga: paczka szla na puli zastepczej ({zastepczy})")
    else:
        eksport.wypisz(f"wykonawca: antigravity ({model_txt})")


def _formatuj_reset(wartosc):
    if not wartosc or not isinstance(wartosc, str):
        return "nieznany"
    try:
        s = wartosc.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return f"{dt:%H:%M} dnia {dt:%Y-%m-%d}"
    except ValueError:
        return "nieznany"


def wypisz_zrob_sam(id_, wynik):
    """Rada dla agenta, gdy paczki nie wykona juz zaden wykonawca kolejki."""
    eksport.wypisz(
        f"Paczka {id_} niewykonana. Zlec ja ponownie przez zlec.py pod nowym ID "
        f"(inny wykonawca albo po resecie) albo zrob sam we wlasnej sesji; "
        f"szczegoly: {Path(wynik) / 'RAPORT.md'}."
    )


def wypisz_rade_po_limicie(agent, id_, wynik, czekajacy_konczy=False):
    """Po limicie bez nastepnego wykonawcy w tym procesie: rada "zrob sam" tylko wtedy, gdy paczki
    nie przejmie nikt z kolejki. Paczka z GOTOWA wraca do kolejki relaya, a relay przekaze ja wykonawcy, ktory
    bedzie dostepny w ciagu max_czekanie_min (wiadra.kto_przejmie); wtedy zamiast rady zapowiedz przejecia."""
    kto = None
    if agent and (KORZEN / agent / "input" / id_ / "GOTOWA").is_file():
        try:
            kto = wiadra.kto_przejmie(KORZEN, agent, id_)
        except Exception:               # noqa: BLE001 - przy bledzie oceny zostaje dotychczasowa rada
            kto = None
    if not kto:
        wypisz_zrob_sam(id_, wynik)
        return False
    eksport.wypisz(
        f"Paczka {id_} zostaje w kolejce i ruszy sama: przejmie ja {wiadra.ETYKIETY.get(kto, kto)} "
        f"(relay, gdy bedzie miejsce; wynik trafi do _nowe.json)."
    )
    return True


def wypisz_limit(id_, wynik, done_dane, nastepny=None, agent=None):
    """`nastepny`: wykonawca, ktory przejmie paczke po limicie (wtedy bez rady, by robic ja samemu).
    `agent`: pas paczki; bez nastepnego wykonawcy rada tylko, gdy paczki nie przejmie relay."""
    limit = done_dane.get("limit") if isinstance(done_dane.get("limit"), dict) else {}
    kolejnosc = [k for k in ("gemini", "claude") if k in limit]
    kolejnosc += [k for k in limit if k not in kolejnosc]
    rodzaje = {"5h": "5 h", "tydzien": "tygodniowy"}
    czesci = []
    for nazwa in kolejnosc:
        wpis = limit.get(nazwa) if isinstance(limit.get(nazwa), dict) else {}
        rodzaj = rodzaje.get(wpis.get("rodzaj"), "nieznany")
        reset = _formatuj_reset(wpis.get("reset"))
        czesci.append(f"pula {nazwa}: limit {rodzaj}, reset {reset}")
    opis = "; ".join(czesci) if czesci else "brak szczegolow"
    eksport.wypisz(f"LIMIT ANTIGRAVITY: {opis}.")
    if nastepny:
        eksport.wypisz(f"Paczka {id_} niewykonana w Antigravity; przejmie ja wykonawca {nastepny}.")
    else:
        wypisz_rade_po_limicie(agent, id_, wynik)


def _wypisz_pauze(p):
    kto = p.get("kto") or "nieznany"
    powod = p.get("powod") or "-"
    do = p.get("do") or "?"
    eksport.wypisz(f"kolejka: pauza ciezkiej pracy ({kto}: {powod}) do {do}; bramka ruszy po niej")


def dostarcz_wynik(
    agent,
    id_,
    wynik,
    pas=None,
    cfg=None,
    pasy_plik=None,
    timeout_min=240,
    spij=time.sleep,
    wykonawca_info=None,
    koniec=None,
    wypisano_pauze=False,
):
    """Dla gotowego DONE.json: czeka na bramke (AUTO.json), zapisuje POWIADOMIONY, uruchamia odbior.py i wypisuje."""
    pasy_sc = Path(pasy_plik or PASY or KORZEN / "_narzedzia" / "pasy.json")
    if cfg is None:
        try:
            cfg = eksport.wczytaj_config(pasy_sc)
        except (OSError, ValueError):
            cfg = {}
    if pas is None:
        pas = (cfg.get("pasy") or {}).get(agent) or {}
    pas_dir = KORZEN / agent
    wynik = Path(wynik)
    done = wynik / "DONE.json"
    auto = wynik / "AUTO.json"
    deadline = koniec if koniec is not None else (time.time() + timeout_min * 60)

    uruchomiono_auto = False
    czekanie_auto_s = 0.0
    ostatni_czas_auto = None
    widziano_pauze_auto = False
    wypisano_bramke = False
    while pas.get("bramka") and not auto.is_file():
        teraz = time.time()
        if teraz >= deadline:
            eksport.wypisz(f"UPLYNAL CZAS: brak wyniku paczki {id_} w pasie {agent} po {timeout_min} min. "
                           f"Sprawdz _logi/relay_{agent}.log.")
            return 3
        pauza_akt = pauza.aktywna(teraz=teraz, korzen=KORZEN)
        if pauza_akt:
            if not wypisano_pauze:
                _wypisz_pauze(pauza_akt)
                wypisano_pauze = True
            widziano_pauze_auto = True
            ostatni_czas_auto = None
            uruchomiono_auto = False
            spij(CO_ILE_S)
            continue
        wypisano_pauze = False
        if wiadra.bramka_czeka(KORZEN, teraz):
            # bramka czeka na miejsce pracy lokalnej albo bezpiecznik (wiadra.py): czas czekania nie biegnie
            if not wypisano_bramke:
                eksport.wypisz("kolejka: bramka czeka na miejsce pracy lokalnej albo spadek temperatury")
                wypisano_bramke = True
            widziano_pauze_auto = True
            ostatni_czas_auto = None
            spij(CO_ILE_S)
            continue
        if ostatni_czas_auto is None:
            if not widziano_pauze_auto:
                try:
                    czekanie_auto_s = max(0.0, teraz - done.stat().st_mtime)
                except OSError:
                    czekanie_auto_s = 0.0
        else:
            czekanie_auto_s += max(0.0, teraz - ostatni_czas_auto)
        ostatni_czas_auto = teraz
        if czekanie_auto_s > AUTO_CZEKAJ_S:
            break
        trwa = wynik / "AUTO_trwa"
        try:
            swiezy = teraz - trwa.stat().st_mtime < AUTO_TRWA_MAX_S
        except OSError:
            swiezy = False
        if not uruchomiono_auto and not swiezy:
            eksport.uruchom_w_tle([_pythonw(), "-I", str(Path(__file__).with_name("odbior_auto.py")),
                                   "--config", str(pasy_sc), "--pas", agent])
            uruchomiono_auto = True
        spij(CO_ILE_S)

    d = _json(done)
    try:
        (wynik / "POWIADOMIONY").write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + " czekaj.py\n", encoding="utf-8")
    except OSError:
        pass
    eksport.uruchom_w_tle([_pythonw(), "-I", str(Path(__file__).with_name("odbior.py")),
                           "--config", str(pasy_sc), "--pas", agent])
    a = _json(auto)
    eksport.wypisz(f"WYNIK GOTOWY: {wynik}")
    eksport.wypisz(f"status: {d.get('status', '?')}; podsumowanie: {str(d.get('podsumowanie', ''))[:300]}")
    if a:
        eksport.wypisz(f"bramka: {a.get('bramka')}; poziom: {a.get('poziom')}; galaz: {a.get('galaz')}; "
                       f"powody: {', '.join(a.get('powody') or []) or '-'}")
    _wypisz_wykonawce(pas_dir, agent, id_, wynik, d, pas=pas, cfg=cfg, wykonawca_info=wykonawca_info)
    eksport.wypisz("Dalej: odbior wedlug README kolejki (poziom z AUTO.json), potem ODBIOR.md.")
    return 0


def czekaj(agent, id_, timeout_min=240, spij=time.sleep, nastepny=None):
    """`nastepny`: wykonawca po Antigravity (zlec.py); przy kodzie 5 zastepuje rade, by robic paczke samemu."""
    pasy_plik = Path(PASY or KORZEN / "_narzedzia" / "pasy.json")
    try:
        cfg = eksport.wczytaj_config(pasy_plik)
        pas = (cfg.get("pasy") or {}).get(agent) or {}
    except (OSError, ValueError):
        cfg, pas = {}, {}
    pas_dir = KORZEN / agent
    # znacznik CZEKAJACY (PID) w paczce: relay nie przekazuje jej sam, dopoki ktos czeka na wynik
    # (zlec.py wola czekaj w tym samym procesie: znacznik juz stoi i zostaje jego)
    folder_paczki = pas_dir / "input" / id_
    wlasny = wiadra.oznacz_czekajacego(folder_paczki, "czekaj.py")
    try:
        return _czekaj_petla(agent, id_, timeout_min, spij, nastepny, pasy_plik, cfg, pas, pas_dir)
    finally:
        if wlasny:
            wiadra.zdejmij_czekajacego(folder_paczki)


def _czekaj_petla(agent, id_, timeout_min, spij, nastepny, pasy_plik, cfg, pas, pas_dir):
    koniec = time.time() + timeout_min * 60
    brak_pulsu = 0
    wypisano_pauze = False
    while time.time() < koniec:
        teraz = time.time()
        pauza_akt = pauza.aktywna(teraz=teraz, korzen=KORZEN)
        if not pauza_akt:
            wypisano_pauze = False
        wynik = znajdz_wynik(pas_dir, id_)
        done = wynik / "DONE.json" if wynik else None
        if done and done.is_file():
            d = _json(done)
            if d.get("status") == "limit":
                try:
                    (wynik / "POWIADOMIONY").write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + " czekaj.py\n",
                                                        encoding="utf-8")
                except OSError:
                    pass
                eksport.uruchom_w_tle([_pythonw(), "-I", str(Path(__file__).with_name("odbior.py")),
                                       "--config", str(pasy_plik), "--pas", agent])
                wypisz_limit(id_, wynik, d, nastepny=nastepny, agent=agent)
                return 5
            return dostarcz_wynik(
                agent, id_, wynik, pas=pas, cfg=cfg, pasy_plik=pasy_plik,
                timeout_min=timeout_min, spij=spij, koniec=koniec, wypisano_pauze=wypisano_pauze,
            )
        if pauza_akt and not wypisano_pauze:
            _wypisz_pauze(pauza_akt)
            wypisano_pauze = True
        if kolejka_zyje(pas_dir, teraz=teraz):
            brak_pulsu = 0
        else:
            brak_pulsu += 1
            if brak_pulsu >= BRAK_PULSU_PROB:
                wypisz_brak_kolejki(agent, id_, pas_dir)
                return 4
        spij(CO_ILE_S)
    eksport.wypisz(f"UPLYNAL CZAS: brak wyniku paczki {id_} w pasie {agent} po {timeout_min} min. "
                   f"Sprawdz _logi/relay_{agent}.log.")
    return 3


def main(argv=None):
    ap = argparse.ArgumentParser(description="Czeka na wynik paczki z kolejki Antigravity")
    ap.add_argument("agent")
    ap.add_argument("id")
    ap.add_argument("--timeout-min", type=float, default=240)
    a = ap.parse_args(argv)
    if not re.fullmatch(r"agent_\d{4}", a.agent) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", a.id):
        eksport.wypisz("uzycie: czekaj.py agent_00NN <ID paczki>")
        return 2
    return czekaj(a.agent, a.id, a.timeout_min)


if __name__ == "__main__":
    sys.exit(main())
