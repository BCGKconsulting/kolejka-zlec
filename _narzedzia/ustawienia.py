"""Ustawienia kolejki: wszystkie sciezki zalezne od srodowiska w jednym miejscu.

Kazda wartosc mozna nadpisac zmienna srodowiskowa; bez niej obowiazuje wartosc domyslna wzgledem repozytorium
(katalog nadrzedny `_narzedzia`) albo katalogu domowego uzytkownika.

| Zmienna                        | Domyslnie                                   | Znaczenie                                      |
|--------------------------------|---------------------------------------------|------------------------------------------------|
| KOLEJKA_KORZEN                 | katalog repozytorium (rodzic `_narzedzia`)  | katalog glowny kolejki (pasy, `_logi`, ...)    |
| KOLEJKA_SDK_RUN                | <korzen>/_sdk_run                           | katalog zewnetrznego uruchamiacza `sdk_run.py` |
| KOLEJKA_ANTIGRAVITY_ROZMOWY    | ~/.gemini/antigravity/conversations         | dane rozmow Antigravity (odczyt modelu)        |
| KOLEJKA_CLAUDE_CONFIG_A        | ~/.claude                                   | CLAUDE_CONFIG_DIR konta subskrypcji A          |
| KOLEJKA_CLAUDE_CONFIG_B        | ~/.claude-b                                 | CLAUDE_CONFIG_DIR konta subskrypcji B          |
| KOLEJKA_WZORZEC_ZADANIA        | [A-Z][A-Z0-9]*-[0-9]+                       | numer zadania w ID paczki (np. ZAD-12)         |

Moduly czytaja te wartosci przy imporcie do wlasnych stalych (np. `relay_antigravity.KORZEN`), wiec testy
moga je podmieniac per modul.
"""
import os
from pathlib import Path

KOD = Path(__file__).resolve().parent


def _sciezka(zmienna, domyslna):
    wartosc = (os.environ.get(zmienna) or "").strip()
    return Path(wartosc).expanduser() if wartosc else Path(domyslna)


KORZEN = _sciezka("KOLEJKA_KORZEN", KOD.parent)
SDK_RUN_DIR = _sciezka("KOLEJKA_SDK_RUN", KORZEN / "_sdk_run")
ANTIGRAVITY_ROZMOWY = _sciezka("KOLEJKA_ANTIGRAVITY_ROZMOWY",
                               Path.home() / ".gemini" / "antigravity" / "conversations")
KONTA_SUBSKRYPCJI = {
    "A": _sciezka("KOLEJKA_CLAUDE_CONFIG_A", Path.home() / ".claude").as_posix(),
    "B": _sciezka("KOLEJKA_CLAUDE_CONFIG_B", Path.home() / ".claude-b").as_posix(),
}
WZORZEC_ZADANIA = (os.environ.get("KOLEJKA_WZORZEC_ZADANIA") or "").strip() or r"[A-Z][A-Z0-9]*-\d+"
