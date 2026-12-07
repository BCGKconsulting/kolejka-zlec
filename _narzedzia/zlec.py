"""Zlec i czekaj: jedno polecenie do zlecenia pracy jednorazowemu agentowi w Antigravity.

Tworzy paczke w pasie agenta, dolacza materialy, stawia GOTOWA i czeka na wynik (budzik czekaj.py).
Uruchamiaj w tle w swojej sesji: gdy wynik jest gotowy, polecenie sie konczy, a aplikacja wznawia Twoj czat.

Uzycie:
  python -I zlec.py agent_00NN <ID> --cel "co ma powstac i po co" [--kryterium "..."]... [--material plik_lub_folder]...
                    [--polecenie plik.md] [--typ dokument|kod|recenzja] [--model nazwa]
                    [--baza HASH] [--porownaj HASH] [--siec] [--bez-czekania] [--timeout-min 240]
                    [--wykonawca auto|subskrypcja|antigravity|api] [--max-usd N]
- <ID>: numer zadania, np. ZAD-970; kolejna paczka do tego samego zadania: ZAD-970-b.
- --polecenie: plik z pelnym opisem zadania (zamiast albo obok --cel); jego tresc trafia do paczki w calosci.
- --material: plik albo folder kopiowany do paczki (mozna podac wiele razy).
- --model: opcjonalny model rozmowy (np. neon-high, sonnet); bez podania decyduje relay (model_domyslny z pasy.json).
- --siec: zezwala na odczyt publicznych stron w internecie (ustawia Typ dokument; tylko dla paczek bez repozytorium).
- --wykonawca: auto (domyslnie: kolejnosc z wykonawcy.json; wykonawcy wpisani przed antigravity sa probowani od razu,
  a GOTOWA staje dopiero, gdy przychodzi kolej Antigravity; przy kodzie 4/5 kolejny wlaczony), subskrypcja
  (wymusza subskrypcje, GOTOWA nie staje), antigravity albo api.
- --max-usd: limit kwoty USD dla wykonawcy api (najwyzej 20; domyslnie z wykonawcy.json).
Wspolna pula miejsc: paczke bierze pierwszy wlaczony wykonawca z `kolejnosc`, ktory ma
miejsce (Antigravity: zeton, pula niewyczerpana, swiezy relay.puls; subskrypcja/api: wolne miejsce rownolegle,
dzienny limit USD api, miejsce pracy lokalnej). Gdy nikt nie ma miejsca, paczka czeka, a zlec.py sprawdza co ok.
30 s; start lokalny (subskrypcja, api) czeka tez na bezpiecznik termiczny. Kazde zlecenie drukuje linie stanu.
  python -I zlec.py --stan                  tabela stanu wiader (kod 0)
  python -I zlec.py agent_00NN <ID> --wycofaj   usuwa GOTOWA i przenosi paczke do input/_archiwum (gdy nie ruszyla)
Paczka bez czekajacego agenta: zlec.py pilnuje paczki znacznikiem input/<ID>/CZEKAJACY (PID); po jego
zakonczeniu (takze przy --bez-czekania i kodzie 5) paczke z GOTOWA przekazuje dalej relay wedlug tych samych wiader.
Kody: 0 wynik gotowy (albo paczka zlozona przy --bez-czekania, --stan, --wycofaj), 2 zle wywolanie,
      3 uplynal czas oczekiwania, 4 kolejka nie odbiera (Antigravity nie dziala i brak innego wykonawcy),
      5 wyczerpane limity Antigravity albo brak miejsca u wszystkich wykonawcow dluzej niz max_czekanie_min
        (paczka zostaje w kolejce i ruszy sama; mozna ja wycofac --wycofaj i zrobic samodzielnie).
"""
import argparse
import os
import re
import shutil
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import czekaj  # noqa: E402
import eksport  # noqa: E402
import wiadra  # noqa: E402
import wykonawcy  # noqa: E402

CO_ILE_S = wiadra.CO_ILE_S


def _teraz():
    return time.time()          # testy podmieniaja (symulowany zegar)


def _spij(sekundy):
    time.sleep(sekundy)         # testy podmieniaja


def mozliwi_wykonawcy(nazwy, cfg_wyk):
    """Wykonawcy z listy, ktorzy moga przejac paczke (subskrypcja tylko z poprawnym kontem)."""
    return [n for n in nazwy if wykonawcy.czy_obslugiwany(n)
            and (n != "subskrypcja" or wykonawcy.aktywne_konto_subskrypcji(cfg_wyk)[0])]


def postaw_gotowa(folder):
    """GOTOWA zawsze na koncu: relay bierze tylko gotowe paczki."""
    (Path(folder) / "GOTOWA").write_text("", encoding="utf-8")


def zloz_paczke(a, pas, gotowa=True):
    lane = czekaj.KORZEN / a.agent
    folder = lane / "input" / a.id
    if folder.exists() or (lane / "input" / "_archiwum" / a.id).exists() or czekaj.znajdz_wynik(lane, a.id):
        raise ValueError(f"paczka {a.id} juz istnieje w pasie {a.agent}; uzyj kolejnego ID, np. {a.id}-b")
    tresc = ""
    if a.polecenie:
        tresc = Path(a.polecenie).read_text(encoding="utf-8-sig").strip()
    if not a.cel and not tresc:
        raise ValueError("podaj --cel albo --polecenie")
    ma_repo = bool(pas.get("zrodlo"))
    if a.siec:
        typ = a.typ or "dokument"
        if typ == "kod" or (typ == "recenzja" and ma_repo):
            raise ValueError("--siec tylko dla paczek bez repozytorium (Typ dokument, bez repo takze recenzja)")
    else:
        typ = a.typ or ("kod" if ma_repo else "dokument")
    if typ == "dokument" and (a.baza or a.porownaj):
        raise ValueError("--baza i --porownaj sa niedozwolone przy Typie dokument")
    linie = [f"# Paczka {a.id}", "",
             f"- **Folder agenta:** {a.agent}", f"- **Zleca:** {a.agent}", f"- **Data:** {date.today().isoformat()}"]
    if a.model:
        linie.append(f"- **Model:** {a.model}")
    linie.append(f"- **Typ:** {typ}")
    if a.baza:
        linie.append(f"- **Baza:** {a.baza}")
    if a.porownaj:
        linie.append(f"- **Porownaj:** {a.porownaj}")
    if a.siec:
        linie.append("- **Sieć:** tak")
    linie += ["", "## Cel", a.cel or "Opis zadania jest w sekcji „Zadanie” poniżej."]
    if tresc:
        linie += ["", "## Zadanie", tresc]
    if a.material:
        linie += ["", "## Materiały", "Pliki do pracy są w `materialy\\` tej paczki:"]
        linie += [f"- `materialy\\{Path(m).name}`" for m in a.material]
    linie += ["", "## Kryteria odbioru"]
    if a.kryterium:
        kryteria = list(a.kryterium)
    else:
        kryteria = ["Wynik odpowiada na cel paczki w całości.",
                    "`RAPORT.md` podaje krótko, co powstało i gdzie, oraz czego nie udało się zrobić."]
        if typ == "dokument":
            kryteria.append("Pliki wynikowe są w `pliki\\` folderu wyniku.")
        if a.siec:
            kryteria.append("Każdy fakt z sieci ma w raporcie źródło: adres strony i datę dostępu.")
    linie += [f"{i}. {k}" for i, k in enumerate(kryteria, 1)]
    linie += ["", "## Czego nie robić",
              "- Nie wychodź poza zakres paczki i nie dodawaj rzeczy, o które nikt nie prosił.",
              "- Gdy czegoś nie wiesz albo nie ma tego w materiałach, napisz to wprost zamiast zgadywać.", ""]
    folder.mkdir(parents=True)
    for m in a.material or []:
        src = Path(m)
        cel = folder / "materialy" / src.name
        cel.parent.mkdir(exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, cel)
        else:
            shutil.copy2(src, cel)
    (folder / "PACZKA.md").write_text("\n".join(linie), encoding="utf-8")
    if gotowa:
        postaw_gotowa(folder)
    return folder


def pokaz_stan():
    """zlec.py --stan: tabela stanu wiader (do 12 wierszy)."""
    korzen = czekaj.KORZEN
    teraz = _teraz()
    cfg_wyk = wykonawcy.wczytaj_konfiguracje(korzen=korzen)
    pomiar = wiadra.odczytaj_termike(korzen, teraz=teraz)
    eksport.wypisz(wiadra.tabela_stanu(wiadra.stan_kolejki(korzen, cfg_wyk, teraz=teraz, pomiar=pomiar)))
    return 0


def wycofaj(agent, id_):
    """--wycofaj: usuwa GOTOWA i przenosi input\\<ID> do input\\_archiwum, jesli paczka jeszcze nie ruszyla."""
    lane = czekaj.KORZEN / agent
    folder = lane / "input" / id_
    if not folder.is_dir():
        eksport.wypisz(f"NIE WYCOFANO: brak paczki {id_} w {lane / 'input'}")
        return 2
    if not wykonawcy._zajmij_blokade_z_czekaniem(lane):
        eksport.wypisz("NIE WYCOFANO: blokada pasa (relay.lock) zajeta; sprobuj ponownie za chwile")
        return 2
    try:
        zajeta, powod = wykonawcy._antigravity_trwa(lane, agent, id_)
        if zajeta:
            eksport.wypisz(f"NIE WYCOFANO: {powod}; paczka juz ruszyla, czekaj na wynik")
            return 2
        cel = lane / "input" / "_archiwum" / id_
        if os.path.lexists(cel):
            eksport.wypisz(f"NIE WYCOFANO: {cel} juz istnieje")
            return 2
        try:
            (folder / "GOTOWA").unlink(missing_ok=True)
            cel.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(cel))
        except OSError as e:
            eksport.wypisz(f"NIE WYCOFANO: {e}")
            return 2
    finally:
        wykonawcy.relay.zwolnij_blokade_pasa(lane)
    eksport.wypisz(f"WYCOFANO: paczka {id_} przeniesiona do {cel}. Zrob ja samodzielnie albo zlec ponownie "
                   f"pod nowym ID.")
    return 0


def czekaj_na_miejsce(a, folder, cfg_wyk, pozostali, lokalna_api):
    """Wybiera pierwszego wykonawce z miejscem; gdy nikt nie ma miejsca, czeka (co CO_ILE_S) najdluzej
    max_czekanie_min. Zwraca (nazwa, stan, None) albo (None, stan, powod: 'nikt'|'za_dlugo'|'wycofana')."""
    korzen = czekaj.KORZEN
    maks_s = wiadra.konfiguracja(cfg_wyk)["max_czekanie_min"] * 60
    start = _teraz()
    wypisano = zarejestrowano = False
    try:
        while True:
            teraz = _teraz()
            if not folder.is_dir():
                eksport.wypisz(f"Paczka {a.id} wycofana z kolejki; koncze czekanie.")
                return None, None, "wycofana"
            pomiar = wiadra.odczytaj_termike(korzen, teraz=teraz)
            wybor, st = wiadra.wybierz(korzen, cfg_wyk, pozostali, a.agent, a.id, teraz=teraz, pomiar=pomiar,
                                       lokalna_api=lokalna_api)
            if wybor:
                etykieta = st["wykonawcy"][wybor]["etykieta"]
                if not wypisano:
                    eksport.wypisz(wiadra.linia_stanu(st, etykieta))
                else:
                    eksport.wypisz(f"kolejka: miejsce wolne po {int((teraz - start) // 60)} min; "
                                   f"paczka -> {etykieta}")
                return wybor, st, None
            nazwa, za_s, nieznany = wiadra.szacunek(st, pozostali)
            ag = st["wykonawcy"]["antigravity"]
            if nazwa is None and "antigravity" in pozostali and ag["wlaczony"] and not ag["puls"]:
                # tylko brak pulsu relaya: jak dotad czekaj.py daje kolejce ok. 2 min, potem kod 4 i przejscia
                eksport.wypisz(wiadra.linia_stanu(st, "Antigravity (kolejka nie odbiera, czekam na puls)"))
                return "antigravity", st, None
            if not wypisano:
                eksport.wypisz(wiadra.linia_stanu(st, "czeka w kolejce"))
                eksport.wypisz(f"najblizsze miejsce: {wiadra.opis_najblizszego(st, pozostali)}")
                wypisano = True
            uplynelo = teraz - start
            if nazwa is None:
                return None, st, "nikt"
            if uplynelo >= maks_s or (za_s is not None and za_s > maks_s - uplynelo and not nieznany):
                return None, st, "za_dlugo"
            if not zarejestrowano:
                wiadra.zapisz_czekanie(korzen, a.agent, a.id, teraz=teraz)
                zarejestrowano = True
            _spij(CO_ILE_S)
    finally:
        if zarejestrowano:
            wiadra.usun_czekanie(korzen, a.agent, a.id)


def brak_miejsca(a, folder, cfg_wyk, st, powod, kandydaci, pozostali):
    """Konczy zlecenie bez wykonawcy kodem 5: paczka zostaje w kolejce (GOTOWA), agent moze ja wycofac."""
    maks = wiadra.konfiguracja(cfg_wyk)["max_czekanie_min"]
    ag_w_grze = "antigravity" in pozostali
    if (ag_w_grze or a.wykonawca == "auto") and not (folder / "GOTOWA").is_file():
        postaw_gotowa(folder)          # paczka zostaje w kolejce relaya i ruszy sama, gdy wroci zeton
    if powod == "nikt":
        opis = "zaden wykonawca nie bedzie dostepny (wylaczeni albo zablokowani)"
    else:
        opis = f"brak miejsca u wykonawcow dluzej niz {maks:g} min ({wiadra.opis_najblizszego(st, pozostali)})"
    eksport.wypisz(f"KOLEJKA PELNA: {opis}.")
    if ag_w_grze or (a.wykonawca == "auto" and powod != "nikt"):
        eksport.wypisz(f"Paczka {a.id} zostaje w kolejce i ruszy sama: relay przekaze ja pierwszemu wykonawcy, "
                       f"u ktorego zwolni sie miejsce (wynik trafi do _nowe.json).")
    else:
        eksport.wypisz(f"Paczka {a.id} zostaje w kolejce pasa, ale zaden wlaczony wykonawca nie przejmie jej sam.")
    eksport.wypisz(f"Mozesz ja wycofac i zrobic samodzielnie: python -I {Path(__file__).resolve()} "
                   f"{a.agent} {a.id} --wycofaj")
    return 5


def main(argv=None):
    ap = argparse.ArgumentParser(description="Zlec prace agentowi w Antigravity i czekaj na wynik")
    ap.add_argument("agent", nargs="?")
    ap.add_argument("id", nargs="?")
    ap.add_argument("--cel")
    ap.add_argument("--polecenie")
    ap.add_argument("--kryterium", action="append")
    ap.add_argument("--material", action="append")
    ap.add_argument("--typ", choices=["dokument", "kod", "recenzja"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--baza")
    ap.add_argument("--porownaj")
    ap.add_argument("--siec", action="store_true")
    ap.add_argument("--bez-czekania", action="store_true")
    ap.add_argument("--timeout-min", type=float, default=240)
    ap.add_argument("--wykonawca", choices=["auto", "subskrypcja", "antigravity", "api"], default="auto")
    ap.add_argument("--max-usd", type=float, default=None)
    ap.add_argument("--stan", action="store_true", help="tabela stanu wiader kolejki (bez agenta i ID)")
    ap.add_argument("--wycofaj", action="store_true", help="wycofuje paczke, ktora jeszcze nie ruszyla")
    a = ap.parse_args(argv)
    if a.stan and a.agent is None and a.id is None:
        return pokaz_stan()
    if (a.stan or not a.agent or not a.id or not re.fullmatch(r"agent_\d{4}", a.agent)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", a.id)):
        eksport.wypisz("uzycie: zlec.py agent_00NN <ID> --cel \"...\" (ID: litery, cyfry, myslniki); "
                       "zlec.py --stan; zlec.py agent_00NN <ID> --wycofaj")
        return 2
    if a.wycofaj:
        return wycofaj(a.agent, a.id)
    pasy_plik = Path(czekaj.PASY or czekaj.KORZEN / "_narzedzia" / "pasy.json")
    try:
        if a.max_usd is not None:
            wykonawcy.wybierz_max_usd(a.max_usd)
        if a.bez_czekania and a.wykonawca in ("api", "subskrypcja"):
            raise ValueError(f"--bez-czekania nie dziala z --wykonawca {a.wykonawca}")
        cfg = eksport.wczytaj_config(pasy_plik)
        pas = (cfg.get("pasy") or {}).get(a.agent)
        if pas is None or not (czekaj.KORZEN / a.agent).is_dir():
            raise ValueError(f"agent {a.agent} nie ma pasa w kolejce; dodaj go do pasy.json i utworz folder pasa")
        for m in a.material or []:
            if not Path(m).exists():
                raise ValueError(f"brak materialu: {m}")
        cfg_wyk = wykonawcy.wczytaj_konfiguracje(korzen=czekaj.KORZEN)
        if a.wykonawca == "subskrypcja":
            if not wykonawcy.aktywne_konto_subskrypcji(cfg_wyk)[0]:
                raise ValueError("--wykonawca subskrypcja: subskrypcja wylaczona albo brak poprawnego konta")
            przed = ["subskrypcja"]
        elif a.wykonawca == "auto":
            przed = wykonawcy.przed_antigravity(cfg_wyk)
        else:
            przed = []
        # GOTOWA dopiero, gdy paczke bierze Antigravity (wiadra decyduja o wykonawcy); --bez-czekania: od razu
        folder = zloz_paczke(a, pas, gotowa=a.bez_czekania)
    except (OSError, ValueError) as e:
        eksport.wypisz(f"NIE ZLECONO: {e}")
        return 2
    korzen = czekaj.KORZEN
    model_txt = a.model or "domyslny wg typu"
    if a.wykonawca in ("api", "subskrypcja"):
        eksport.wypisz(f"ZLECONO: {folder} (wykonawca: {a.wykonawca}, model {model_txt}).")
    else:
        eksport.wypisz(f"ZLECONO: {folder} (model {model_txt}). Start rozmowy do ok. minuty.")
    if a.bez_czekania:
        st = wiadra.stan_kolejki(korzen, cfg_wyk, agent=a.agent, teraz=_teraz(),
                                 pomiar=wiadra.odczytaj_termike(korzen, teraz=_teraz()))
        eksport.wypisz(wiadra.linia_stanu(st, "Antigravity (kolejka relaya, bez czekania)"))
        if przed:
            eksport.wypisz(
                f"--bez-czekania: paczka czeka w kolejce relaya; relay przekaze ja pierwszemu wykonawcy z miejscem "
                f"(najpierw {przed[0]}), a wynik trafi do _nowe.json."
            )
        pas_dir = czekaj.KORZEN / a.agent
        if not czekaj.kolejka_zyje(pas_dir):
            czekaj.wypisz_brak_kolejki(a.agent, a.id, pas_dir)
            return 4
        return 0
    # znacznik CZEKAJACY (PID tego procesu): relay nie przekazuje paczki sam, dopoki zlec.py zyje
    wiadra.oznacz_czekajacego(folder, "zlec.py")
    try:
        return prowadz(a, folder, pas, pasy_plik, cfg_wyk, przed)
    finally:
        wiadra.zdejmij_czekajacego(folder)


def prowadz(a, folder, pas, pasy_plik, cfg_wyk, przed):
    """Wybor wykonawcy, czekanie na miejsce i przejscia (paczka pilnowana przez ten proces)."""
    korzen = czekaj.KORZEN
    kandydaci = mozliwi_wykonawcy(wykonawcy.nastepni_wykonawcy(cfg_wyk, po=None, tryb=a.wykonawca), cfg_wyk)
    lokalna_api = wykonawcy.czy_terminal({"repo": bool(pas.get("zrodlo"))}, cfg_wyk.get("api") or {})
    ostatni_kod = 4
    if a.wykonawca in ("api", "subskrypcja"):
        powod_dalej = f"opcja --wykonawca {a.wykonawca}"
    elif przed:
        powod_dalej = "pierwszy w kolejnosci"
    else:
        powod_dalej = "antigravity wylaczone"
    przejscie = False              # True po kodzie 4/5 z Antigravity albo po nieudanym wykonawcy
    rada_po_limicie = False        # kod 5 z nastepnym wykonawca: rada "zrob sam" dopiero, gdy wszyscy zawioda
    pozostali = list(kandydaci)
    if not kandydaci:              # wszyscy wylaczeni: nikt nie przejmie paczki
        st = wiadra.stan_kolejki(korzen, cfg_wyk, agent=a.agent, teraz=_teraz(),
                                 pomiar=wiadra.odczytaj_termike(korzen, teraz=_teraz()), lokalna_api=lokalna_api)
        eksport.wypisz(wiadra.linia_stanu(st, "brak wykonawcy"))
        return brak_miejsca(a, folder, cfg_wyk, st, "nikt", kandydaci, pozostali)
    while pozostali:
        nazwa, st, powod_braku = czekaj_na_miejsce(a, folder, cfg_wyk, pozostali, lokalna_api)
        if nazwa is None:
            if powod_braku == "wycofana":
                return 5
            return brak_miejsca(a, folder, cfg_wyk, st, powod_braku, kandydaci, pozostali)
        pominieci = pozostali[:pozostali.index(nazwa)]
        if pominieci and not przejscie:
            powod_dalej = "brak miejsca u: " + ", ".join(st["wykonawcy"][n]["etykieta"] for n in pominieci)
        pozostali.remove(nazwa)
        if nazwa == "antigravity":
            if not (folder / "GOTOWA").is_file():
                postaw_gotowa(folder)
            dalej = [n for n in pozostali if n != "antigravity"]
            kod = czekaj.czekaj(a.agent, a.id, a.timeout_min, nastepny=dalej[0] if dalej else None)
            if kod not in (4, 5):
                return kod
            ostatni_kod = kod
            rada_po_limicie = kod == 5 and bool(dalej)
            powod_dalej = wykonawcy.POWOD_KODU.get(kod, f"kod {kod}")
            przejscie = True
            continue
        etykieta = st["wykonawcy"][nazwa]["etykieta"]
        try:
            if nazwa == "subskrypcja" or lokalna_api:
                pomiar = wiadra.czekaj_na_chlodzenie(
                    korzen, wiadra.konfiguracja(cfg_wyk), f"{a.agent} {a.id} ({etykieta})",
                    wypisz=eksport.wypisz, spij=_spij, zegar=_teraz,
                )
            else:
                pomiar = wiadra.odczytaj_termike(korzen, teraz=_teraz())
            if nazwa == "subskrypcja":
                konto, _cfg_dir = wykonawcy.aktywne_konto_subskrypcji(cfg_wyk)
                if przejscie:
                    eksport.wypisz(f"wykonawca: przejscie na subskrypcja {konto} (powod: {powod_dalej})")
                ok, blad = wykonawcy.wykonaj_subskrypcja(
                    a.agent, a.id, pas, pasy_plik,
                    powod=powod_dalej, timeout_min=a.timeout_min,
                    cfg_wyk=cfg_wyk, korzen=czekaj.KORZEN, pomiar=pomiar,
                )
            else:
                if przejscie:
                    eksport.wypisz(f"wykonawca: przejscie na api (powod: {powod_dalej})")
                ok, blad = wykonawcy.wykonaj_api(
                    a.agent, a.id, pas, pasy_plik,
                    powod=powod_dalej, max_usd=a.max_usd, timeout_min=a.timeout_min,
                    cfg_wyk=cfg_wyk, korzen=czekaj.KORZEN, pomiar=pomiar,
                )
        finally:
            wiadra.zwolnij_rezerwacje(korzen, a.agent, a.id)
        if ok:
            return 0
        if blad:
            eksport.wypisz(f"wykonawca {etykieta if nazwa == 'subskrypcja' else nazwa} nie powiodl sie: {blad}")
            if blad != wykonawcy.BLAD_BLOKADY:
                wiadra.zapisz_porazke(korzen, a.agent, a.id, nazwa)   # relay nie da mu tej paczki ponownie
        powod_dalej = f"poprzedni wykonawca ({nazwa}) nie powiodl sie"
        przejscie = True
    if not (folder / "GOTOWA").is_file() and a.wykonawca == "auto":
        postaw_gotowa(folder)      # antigravity nie w kolejce: jak dotad paczka czeka w kolejce relaya
    if rada_po_limicie:
        wynik = czekaj.znajdz_wynik(czekaj.KORZEN / a.agent, a.id)
        czekaj.wypisz_rade_po_limicie(a.agent, a.id, wynik or folder, czekajacy_konczy=True)
    return ostatni_kod


if __name__ == "__main__":
    sys.exit(main())
