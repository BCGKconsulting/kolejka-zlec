"""Podsumowanie korzystania z kolejki Gemini: kto, ile paczek i wywolan, jakim modelem.

Zrodla: _logi/pula_<agent>.log (wpis na zakonczona rozmowe, pisze relay) i foldery output/ pasow.
Wynik: _logi/uzycie.md (nadpisywany). Uruchamia go odbior.py po kazdym przebiegu; recznie:
    python -I uzycie.py [--korzen <katalog kolejki>]
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ustawienia  # noqa: E402
import wiadra  # noqa: E402

KORZEN = ustawienia.KORZEN


def wczytaj_pule(plik):
    wpisy = []
    try:
        for linia in plik.read_text(encoding="utf-8").splitlines():
            try:
                wpisy.append(json.loads(linia))
            except ValueError:
                continue
    except OSError:
        pass
    return wpisy


def bramki_zielone(wyniki):
    """(zielone, zielone_po_powtorzeniu) z AUTO.json folderow wyniku; po powtorzeniu = niepuste `powtorzone`."""
    zielone = po_powt = 0
    for d in wyniki:
        try:
            auto = json.loads((d / "AUTO.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(auto, dict) or auto.get("bramka") != "zielona":
            continue
        zielone += 1
        if auto.get("powtorzone"):
            po_powt += 1
    return zielone, po_powt


def bramki_z_ostrzezeniem_node(wyniki):
    """Liczba AUTO.json z polem `ostrzezenie_node` (Node bramki inny niz .nvmrc repozytorium)."""
    ile = 0
    for d in wyniki:
        try:
            auto = json.loads((d / "AUTO.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(auto, dict) and auto.get("ostrzezenie_node"):
            ile += 1
    return ile


def podsumuj(korzen=KORZEN, teraz=None):
    korzen = Path(korzen)
    teraz = teraz or datetime.now()
    tydzien = teraz - timedelta(days=7)
    wiersze, modele_razem, wykonawcy_razem = [], {}, {}
    koszt_api_razem = 0.0
    po_powtorzeniu_razem = 0
    ostrz_node_razem = 0
    for pas in sorted(p for p in korzen.iterdir() if p.is_dir() and re.fullmatch(r"agent_\d{4}", p.name)):
        wpisy = wczytaj_pule(korzen / "_logi" / f"pula_{pas.name}.log")
        out = pas / "output"
        wyniki = [d for d in out.iterdir() if d.is_dir() and not d.name.startswith("_")] if out.is_dir() else []
        w_toku = sum(1 for d in wyniki if not (d / "DONE.json").is_file())
        odmowy = 0
        for d in wyniki:
            try:
                if json.loads((d / "DONE.json").read_text(encoding="utf-8")).get("model") == "relay":
                    odmowy += 1
            except (OSError, ValueError):
                pass
        zielone, po_powt = bramki_zielone(wyniki)
        po_powtorzeniu_razem += po_powt
        ostrz_node_razem += bramki_z_ostrzezeniem_node(wyniki)
        modele, wykonawcy_pasa, wyw, wyw7, ostatnio = {}, {}, 0, 0, None
        for w in wpisy:
            n = int(w.get("wywolania") or 0)
            wyw += n
            czas = w.get("czas")
            try:
                if czas and datetime.fromisoformat(czas) >= tydzien:
                    wyw7 += n
            except ValueError:
                pass
            ostatnio = max(ostatnio or "", czas or "") or ostatnio
            wyk = str(w.get("wykonawca") or "antigravity").strip().lower()
            konto = str(w.get("konto") or "").strip()
            wyk_klucz = f"{wyk} {konto}" if wyk == "subskrypcja" and konto else wyk
            ile_p = len(w.get("paczki") or [])
            if ile_p:
                wykonawcy_pasa[wyk_klucz] = wykonawcy_pasa.get(wyk_klucz, 0) + ile_p
                wykonawcy_razem[wyk_klucz] = wykonawcy_razem.get(wyk_klucz, 0) + ile_p
            if wyk == "api" and isinstance(w.get("koszt_usd"), (int, float)):
                koszt_api_razem += float(w["koszt_usd"])
            for k, v in (w.get("uzyte") or {}).items():
                if not k.startswith("_"):
                    modele[k] = modele.get(k, 0) + int(v)
                    modele_razem[k] = modele_razem.get(k, 0) + int(v)
        paczki = sum(len(w.get("paczki") or []) for w in wpisy)
        wyk_txt = ", ".join(f"{k}: {v}" for k, v in sorted(wykonawcy_pasa.items(), key=lambda x: (-x[1], x[0]))) or "-"
        wiersze.append((pas.name, len(wpisy), paczki, wyk_txt, wyw, wyw7, w_toku, odmowy, f"{zielone} ({po_powt})",
                        ", ".join(f"{k}: {v}" for k, v in sorted(modele.items(), key=lambda x: -x[1])) or "-",
                        (ostatnio or "-")[:16].replace("T", " ")))
    linie = [f"# Kolejka Gemini: kto korzysta (stan {teraz:%Y-%m-%d %H:%M})", "",
             "Źródło: `_logi/pula_<agent>.log` (zakończone rozmowy i biegi API) i foldery `output`. "
             "Procent puli widac tylko na ekranie Usage w aplikacji Antigravity.", "",
             "| Pas | Rozmowy | Paczki | Wykonawcy | Wywołania razem | Wywołania 7 dni | W toku "
             "| Odmowy relaya | Bramki zielone (po powtórzeniu) | Modele | Ostatnio |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for w in wiersze:
        linie.append("| " + " | ".join(str(x) for x in w) + " |")
    wyk_razem_txt = ", ".join(
        f"{k}: {v}" for k, v in sorted(wykonawcy_razem.items(), key=lambda x: (-x[1], x[0]))
    ) or "-"
    koszt_txt = f" (koszt API: {koszt_api_razem:.4f} USD)" if koszt_api_razem > 0 else ""
    linie += ["", f"Paczki na wykonawcę: {wyk_razem_txt}{koszt_txt}",
              "", "Modele razem: " + (", ".join(f"{k}: {v}" for k, v in sorted(modele_razem.items(),
                                                                                key=lambda x: -x[1])) or "-"),
              "", f"Bramki zielone dopiero po powtórzeniu oblanego polecenia (niestabilne testy): "
                  f"{po_powtorzeniu_razem}",
              "", f"Bramki z ostrzeżeniem: Node bramki inny niż `.nvmrc` repozytorium: {ostrz_node_razem}",
              "", "Pasy bez żadnej rozmowy: " + (", ".join(w[0] for w in wiersze if w[1] == 0) or "brak")]
    linie += ["", "## Wiadra kolejki (stan teraz, temperatura z ostatniego odczytu)", "", "```"]
    try:
        linie.append(wiadra.tabela_stanu(wiadra.stan_kolejki(korzen, pomiar=wiadra.ostatni_pomiar(korzen))))
    except Exception as e:      # stan wiader jest dodatkiem: blad nie psuje podsumowania
        linie.append(f"blad odczytu wiader: {type(e).__name__}: {e}")
    linie.append("```")
    return "\n".join(linie) + "\n"


def zapisz(korzen=KORZEN):
    korzen = Path(korzen)
    cel = korzen / "_logi" / "uzycie.md"
    cel.parent.mkdir(parents=True, exist_ok=True)
    tmp = cel.with_name(f"uzycie.md.{os.getpid()}.tmp")
    tmp.write_text(podsumuj(korzen), encoding="utf-8")
    os.replace(tmp, cel)
    return cel


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--korzen", default=str(KORZEN))
    print(zapisz(ap.parse_args().korzen))
