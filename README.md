# Kolejka paczek zadań dla agentów AI (`_gemini_lane`)

## 1. Co to jest

Zestaw skryptów w Pythonie (Windows), który pozwala zlecać pracę jednorazowym agentom AI w tle, przez plikową kolejkę.
Zlecający (człowiek albo inny agent) wywołuje jedno polecenie `zlec.py`. Skrypt:

1. składa **paczkę** (`PACZKA.md` z celem, kryteriami odbioru i materiałami) w folderze **pasa** (np. `agent_0001\input\<ID>\`);
2. wybiera **wykonawcę** z miejscem w puli (Antigravity, subskrypcja Claude Code albo API);
3. czeka (bez zużycia tokenów) na wynik w `agent_0001\output\<ID>_<data>\` i kończy się, gdy wynik jest gotowy.

Dla pasów z repozytorium kolejka buduje kopię roboczą kodu bez historii git, a po wyniku może uruchomić
**bramkę testów** (automat odbioru) na czystej kopii i założyć gałąź z poprawką.

Całość działa lokalnie na plikach; nie ma serwera ani bazy danych.

## 2. Wymagania

| Składnik | Po co | Wymagany? |
|---|---|---|
| Windows 10/11 | skrypty używają ścieżek i API Windows (`pythonw`, flagi procesów, Harmonogram zadań) | tak |
| Python 3.12+ (tylko biblioteka standardowa) | wszystkie narzędzia; testy pisane i sprawdzane na Pythonie 3.13 | tak |
| Git for Windows | kopie robocze repozytoriów, patche, bramka (Git Bash) | tak dla pasów z repozytorium |
| [Claude Code](https://claude.com/claude-code) (`claude` w `PATH`) z zalogowanym kontem subskrypcji | wykonawca `subskrypcja` (`claude -p`) | opcjonalnie |
| Aplikacja Antigravity (Google) | wykonawca `antigravity` (relay jako sidecar aplikacji, `agentapi`) | opcjonalnie |
| Klucz API Anthropic w zmiennej środowiskowej `ANTHROPIC_API_KEY` oraz zewnętrzny uruchamiacz `sdk_run.py` (patrz 4.5) | wykonawca `api` | opcjonalnie |
| Node.js | tylko gdy bramka testów Twojego repozytorium używa `npm`/`npx`; `brak_inline_style.mjs` | opcjonalnie |

Potrzebny jest co najmniej jeden wykonawca. Najprostszy start: sama **subskrypcja** (Claude Code).

## 3. Instalacja od zera

```powershell
# 1. Sklonuj repozytorium (katalog repozytorium = domyślnie katalog główny kolejki)
git clone <adres-repozytorium> C:\kolejka
cd C:\kolejka\_narzedzia

# 2. Utwórz prawdziwe pliki konfiguracyjne z przykładów (są w .gitignore)
copy pasy.example.json pasy.json
copy wykonawcy.example.json wykonawcy.json

# 3. Utwórz folder pasa (nazwa: agent_ + 4 cyfry), np. pas dokumentowy agent_0002
mkdir ..\agent_0002\input
mkdir ..\agent_0002\output

# 4. Sprawdź, czy wszystko działa: testy narzędzi
python -I -m unittest discover -s tests
```

Nie trzeba instalować żadnych pakietów Pythona.

## 4. Konfiguracja

### 4.1. Ścieżki: `_narzedzia\ustawienia.py`

Wszystkie ścieżki zależne od komputera są w jednym module. Każdą można nadpisać zmienną środowiskową:

| Zmienna | Domyślnie | Znaczenie |
|---|---|---|
| `KOLEJKA_KORZEN` | katalog repozytorium (rodzic `_narzedzia`) | katalog główny kolejki: foldery pasów, `_logi\`, `_nowe.json` |
| `KOLEJKA_SDK_RUN` | `<korzeń>\_sdk_run` | katalog uruchamiacza `sdk_run.py` (wykonawca `api`) |
| `KOLEJKA_ANTIGRAVITY_ROZMOWY` | `%USERPROFILE%\.gemini\antigravity\conversations` | dane rozmów Antigravity (odczyt faktycznie użytego modelu) |
| `KOLEJKA_CLAUDE_CONFIG_A` | `%USERPROFILE%\.claude` | `CLAUDE_CONFIG_DIR` konta subskrypcji A (domyślne, gdy brak `wykonawcy.json`) |
| `KOLEJKA_CLAUDE_CONFIG_B` | `%USERPROFILE%\.claude-b` | jak wyżej, konto B |
| `KOLEJKA_WZORZEC_ZADANIA` | `[A-Z][A-Z0-9]*-\d+` | wyrażenie regularne numeru zadania w ID paczki (np. `ZAD-12` z `ZAD-12-b`) |

Pliki `pasy.json`, `wykonawcy.json` i `prompt_antigravity.md` są szukane w `<korzeń>\_narzedzia\`.
Najprościej zostawić `KOLEJKA_KORZEN` puste i używać katalogu repozytorium jako katalogu kolejki
(foldery pasów i logi są w `.gitignore`).

### 4.2. Pasy: `_narzedzia\pasy.json`

Pas = folder `agent_NNNN` w katalogu kolejki + wpis w `pasy.json` pod tą samą nazwą. Przykład: `pasy.example.json`.

| Klucz | Gdzie | Znaczenie |
|---|---|---|
| `korzen` | globalnie | katalog kolejki; pominięty = wartość z `ustawienia.py` |
| `model_domyslny` | globalnie lub w pasie | model rozmowy Antigravity wg typu paczki: `{"kod": "...", "recenzja": "...", "dokument": "..."}` |
| `git_bash` | globalnie lub w `bramka` | katalog instalacji Git dla poleceń bramki |
| `ping_pul` | globalnie | pas używany do podtrzymania okien pul Antigravity (`false` = wyłączone; domyślnie `agent_0001`) |
| `zaczep_notatek` | globalnie | opcjonalna notatka o wyniku do zewnętrznego systemu (4.4); domyślnie brak = wyłączone |
| `bez_repo` | pas | `true` = pas tylko dla paczek dokumentowych (bez kodu) |
| `zrodlo`, `galaz` | pas | repozytorium źródłowe i gałąź, z której powstają migawki i kopie robocze |
| `wyklucz` | pas | ścieżki pomijane w kopii (np. dane prywatne); patch, który ich dotyka, jest traktowany jak plik zakazany |
| `zakazane_wzorce` | pas | dodatkowe wzorce plików, których zmiana wstrzymuje bramkę (odbiór ręczny) |
| `moduly` | pas | katalogi `node_modules` kopiowane do kopii roboczej (testy w paczce) |
| `testy` | pas | `katalog` (wzorzec błędów `testy_baza.py`) i/lub `polecenia` (lista dozwolonych poleceń testowych dla modelu) |
| `rownolegle` | pas | ile rozmów Antigravity naraz w pasie (domyślnie 1) |
| `bramka` | pas | automat odbioru: `polecenia`, `katalog`, `timeout_min`, `limit_linii`, `limit_plikow`, `przy_zakazanych`, `powtorz_oblane` |

### 4.3. Wykonawcy: `_narzedzia\wykonawcy.json`

Przykład: `wykonawcy.example.json`. Najważniejsze pola:

- `kolejnosc` – w jakiej kolejności próbować wykonawców (`subskrypcja`, `antigravity`, `api`);
- `wlaczone` – włączniki wykonawców;
- `subskrypcja.konta` – nazwy kont i ich katalogi `config_dir` (`CLAUDE_CONFIG_DIR` dla `claude`); `subskrypcja.konto` – aktywne konto (ustawia `przelacznik.py`);
- `api.max_usd`, `api.model_domyslny` – limit kwoty na paczkę (najwyżej 20 USD) i model (`sonnet` albo `opus`);
- `wiadra` – wspólna pula miejsc: pojemność i odnowa żetonów Antigravity, równoległość subskrypcji i API, dzienny limit USD API, próg temperatury CPU (bezpiecznik termiczny), limit pracy lokalnej, `max_czekanie_min`.

Brak pliku = wartości domyślne z `wykonawcy.py` (subskrypcja wyłączona). Relay przekazuje paczki bez czekającego zlecającego do wykonawców lokalnych tylko wtedy, gdy `wykonawcy.json` istnieje.

Włączenie subskrypcji na koncie A:
```powershell
python -I _narzedzia\przelacznik.py subskrypcja A
python -I _narzedzia\przelacznik.py status
```

### 4.4. Zaczep notatek (opcjonalny, domyślnie wyłączony)

`odbior.py` może po każdym wyniku wywołać dowolne polecenie, np. CLI Twojego systemu zadań:
```json
"zaczep_notatek": {
  "polecenie": ["node", "C:\\sciezka\\do\\cli.mjs", "add_note"],
  "katalog": "C:\\sciezka\\do",
  "aktor": "kolejka"
}
```
Wywołanie: `<polecenie...> --json-file <plik> --actor <aktor> --reason "gemini_lane odbior"`. Plik JSON ma pola `id`
(numer zadania wyłuskany z ID paczki wg `KOLEJKA_WZORZEC_ZADANIA`) i `text`. Sukces = kod 0 i `"ok": true` na wyjściu;
przy błędzie wynik zostaje nieodebrany i kolejny przebieg spróbuje ponownie. Bez klucza `zaczep_notatek`
(albo z `"wlaczony": false`) wynik trafia tylko do `_nowe.json`.

### 4.5. Wykonawca `api` i `sdk_run.py` (nie jest częścią repozytorium)

Wykonawca `api` uruchamia zewnętrzny skrypt `<KOLEJKA_SDK_RUN>\sdk_run.py` interpreterem
`<KOLEJKA_SDK_RUN>\.venv\Scripts\python.exe`, z argumentami:
`run --prompt-file <plik> --cwd <katalog> -m <model> --agent <pas> --max-usd <N> --max-turns <N> -o <wynik.md> --overwrite`
oraz opcjonalnie `--task`, `--timeout-min`, `--add-dir` (wiele razy), `--allow-web`, `--allow-bash`.
Kod 0 albo 7 = sukces. Taki uruchamiacz (np. na bazie Claude Agent SDK, klucz z `ANTHROPIC_API_KEY`) musisz
dostarczyć sam. Bez niego zostaw `"api": false` w `wlaczone`.

### 4.6. Antigravity (opcjonalnie)

Relay (`relay_antigravity.py`) uruchamia **wyłącznie aplikacja Antigravity** jako sidecar typu harmonogram, osobno dla
każdego pasa: `pythonw.exe -I <repo>\_narzedzia\relay_antigravity.py --agent agent_0001`. Polecenie `agentapi`,
którym relay zaczyna rozmowy, jest dostępne tylko w procesie sidecara. Projekt Antigravity dla pasa = folder pasa.
Instrukcję dla modelu relay generuje z `prompt_antigravity.md` do `<pas>\INSTRUKCJA.md`.
Sposób rejestrowania sidecara zależy od wersji aplikacji (repozytorium nie zawiera pliku konfiguracji sidecara).
Sprawdź też, czy warunki korzystania z Antigravity pozwalają na taką automatyzację.

### 4.7. Odbiór wyników w tle (zalecane)

Zarejestruj w Harmonogramie zadań Windows uruchamianie co 10 minut:
```powershell
pythonw.exe -I C:\kolejka\_narzedzia\odbior.py --config C:\kolejka\_narzedzia\pasy.json
```
`odbior.py` zapisuje nowe wyniki do `_nowe.json`, wywołuje opcjonalny zaczep notatek, odświeża migawkę `repo\` pasa
i sprząta stare kopie robocze. Zlecenia czekające przez `zlec.py`/`czekaj.py` dostają wynik i bez tego.

## 5. Struktura katalogu kolejki

```
<korzeń>\
  _narzedzia\             skrypty, testy, pasy.json, wykonawcy.json
  _logi\                  logi i stan (wiadra.json, pule.json, stan.html, uzycie.md, ...)
  _nowe.json              nowe wyniki (lista; czyta i czyści dowolny czytnik)
  agent_0001\             pas
    input\<ID>\           paczka: PACZKA.md, materialy\, GOTOWA (paczka gotowa do pracy)
    input\_archiwum\      paczki wycofane albo odebrane
    output\<ID>_<data>\   wynik: RAPORT.md, DONE.json, pliki\, zmiany.patch, MODEL.json, AUTO.json
    prace\<ID>\           kopia robocza paczki z kodem (repo\ + BAZA.json)
    repo\, BAZA.json      migawka repozytorium pasa do czytania
    INSTRUKCJA.md         instrukcja dla modelu (generowana)
```

## 6. Użycie: `zlec.py`

Uruchamiaj w tle; polecenie kończy się, gdy wynik jest gotowy.
```powershell
python -I C:\kolejka\_narzedzia\zlec.py agent_0002 ZAD-1 --cel "co ma powstać i po co"
```
ID paczki: litery, cyfry, myślniki; kolejna paczka do tego samego zadania np. `ZAD-1-b`.

| Opcja | Do czego służy |
|---|---|
| `--cel "…"` | krótki opis, co ma powstać i po co (wymagany, gdy nie ma `--polecenie`) |
| `--polecenie plik.md` | plik z pełnym opisem zadania |
| `--kryterium "…"` | warunek odbioru (wiele razy) |
| `--material ścieżka` | plik albo folder kopiowany do `materialy\` paczki (wiele razy) |
| `--typ` | `dokument`, `kod` albo `recenzja` (domyślnie `kod` w pasie z repo, `dokument` bez repo) |
| `--model` | model rozmowy Antigravity (np. `neon-high`, `sonnet`, `opus-high`); bez podania `model_domyslny` |
| `--baza HASH` / `--porownaj HASH` | commit bazowy / commit „przed” (tylko pas z repo) |
| `--siec` | zezwala na odczyt publicznych stron (tylko paczki bez repozytorium) |
| `--bez-czekania` | tylko składa paczkę; dalej przekaże ją relay |
| `--timeout-min N` | limit czekania (domyślnie 240 min) |
| `--wykonawca` | `auto` (domyślnie), `subskrypcja`, `antigravity`, `api` – wymuszenie wykonawcy |
| `--max-usd N` | limit kwoty dla `api` (najwyżej 20) |
| `--stan` | tabela stanu wiader (bez pasa i ID) |
| `--wycofaj` | wycofuje paczkę, która jeszcze nie ruszyła (do `input\_archiwum`) |

Przykłady:
```powershell
# analiza dokumentów
python -I C:\kolejka\_narzedzia\zlec.py agent_0002 ZAD-2 --cel "Wypisz ryzyka z umowy w tabeli" --material C:\dane\umowa.md
# research w internecie
python -I C:\kolejka\_narzedzia\zlec.py agent_0002 ZAD-3 --cel "Porównaj cenniki trzech dostawców X" --siec
# zmiana w kodzie (pas z repozytorium)
python -I C:\kolejka\_narzedzia\zlec.py agent_0001 ZAD-4 --cel "Dodaj walidację pola email" --baza a1b2c3d --kryterium "Nowy test przechodzi"
# recenzja zmian między dwoma commitami
python -I C:\kolejka\_narzedzia\zlec.py agent_0001 ZAD-5 --typ recenzja --cel "Oceń zmianę" --porownaj 1111111 --baza 2222222
# stan kolejki i wycofanie
python -I C:\kolejka\_narzedzia\zlec.py --stan
python -I C:\kolejka\_narzedzia\zlec.py agent_0002 ZAD-2 --wycofaj
```

Paczkę można też napisać ręcznie: utwórz `input\<ID>\PACZKA.md` (format jak w paczkach z `zlec.py`), opcjonalnie
`materialy\`, na końcu pusty plik `GOTOWA`, i uruchom w tle `python -I _narzedzia\czekaj.py agent_0002 <ID>`.

### Co wraca
- `RAPORT.md` – co zrobiono, spełnienie kryteriów, testy/źródła, braki, pytania;
- `DONE.json` – zapisywany na końcu (`status`: `ok`, `czesciowo`, `blokada`, `limit`);
- `pliki\` (paczki dokumentowe), `zmiany.patch` (paczki z kodem);
- `MODEL.json` – faktycznie użyty model; `AUTO.json` i `ODBIOR_szkic.md` – wynik bramki (pasy z `bramka`).

## 7. Wykonawcy

| Wykonawca | Jak działa | Co trzeba mieć |
|---|---|---|
| `antigravity` | `zlec.py` stawia `GOTOWA`, relay w sidecarze Antigravity zaczyna rozmowę przez `agentapi`; limity pul Claude/Gemini są śledzone w `_logi\pule.json`, przy wyczerpaniu jednej relay przełącza na drugą | aplikacja Antigravity z sidecarem relaya dla pasa |
| `subskrypcja` | lokalnie `claude -p` z `CLAUDE_CONFIG_DIR` aktywnego konta; zmienne płatnego API są usuwane ze środowiska | Claude Code w `PATH`, zalogowane konto, wpis w `subskrypcja.konta` |
| `api` | lokalnie zewnętrzny `sdk_run.py` z limitem USD na paczkę i dziennym limitem | `ANTHROPIC_API_KEY`, `sdk_run.py` (4.5) |

`zlec.py` bierze pierwszego włączonego wykonawcę z `kolejnosc`, który ma miejsce w **wiadrach** (`wiadra.py`).
Gdy nikt nie ma miejsca, czeka (co ok. 30 s) najdłużej `max_czekanie_min`. Gdy wykonawca zawiedzie (albo kolejka
Antigravity nie odbiera / wyczerpała limity), przechodzi do następnego. Start lokalny czeka też na bezpiecznik
termiczny (temperatura CPU). Paczkę, której nikt nie pilnuje (znacznik `CZEKAJACY` z PID-em), przekazuje dalej relay.

## 8. Kody wyjścia

**`zlec.py` i `czekaj.py`:**

| Kod | Znaczenie |
|---|---|
| `0` | wynik gotowy (albo paczka złożona przy `--bez-czekania`, `--stan`, `--wycofaj`) |
| `2` | złe wywołanie, paczki nie zlecono (`NIE ZLECONO`) |
| `3` | upłynął czas oczekiwania (`--timeout-min`) |
| `4` | kolejka nie odbiera (brak świeżego `<pas>\relay.puls` przez ok. 2 min, Antigravity nie działa) i brak innego wykonawcy |
| `5` | wyczerpane limity Antigravity albo brak miejsca u wszystkich wykonawców dłużej niż `max_czekanie_min`; paczka zostaje w kolejce |

Pozostałe: `relay_antigravity.py` – 0 ok, 2 zła konfiguracja, 3 brak `agentapi`, 4 błąd `agentapi`;
`odbior.py` – 0 ok, 1 błąd w pasie, 2 zła konfiguracja; `eksport.py` – 0 ok, 1 błąd, 2 zła konfiguracja,
3 odmowa (paczka w toku albo brudne repo), 4 wykryto pliki o nazwach sekretów, 5 nie udało się podmienić repo;
`pauza.py`, `przelacznik.py` – 0 ok, 2 złe wywołanie.

## 9. Pozostałe narzędzia (`_narzedzia\`)

| Plik | Co robi |
|---|---|
| `czekaj.py` | budzik: czeka na wynik, uruchamia `odbior_auto.py` i `odbior.py`, stawia `POWIADOMIONY` |
| `wiadra.py` | wspólna pula miejsc wykonawców, dzienny limit USD API, bezpiecznik termiczny; stan w `_logi\wiadra.json` |
| `wykonawcy.py` | wykonawcy `subskrypcja` i `api` (wspólny przebieg: kopia robocza, raport, patch, `MODEL.json`) |
| `relay_antigravity.py` | relay Antigravity: kopie robocze, odmowy, start rozmów, limity pul, dyspozytor paczek bez czekającego |
| `okna_pul.py` | okna tygodniowych pul Antigravity, ping po resecie, odstęp między startami rozmów |
| `odbior.py` | zgłaszanie wyników (`_nowe.json`, opcjonalny zaczep notatek), odświeżanie migawki, sprzątanie |
| `odbior_auto.py` | bramka testów na czystej kopii, `AUTO.json`, poziom odbioru, gałąź `gemini-<ID>` przy zielonej bramce |
| `eksport.py` | migawka repozytorium bez historii (z kontrolą nazw sekretów) i kopia `node_modules` |
| `testy_baza.py` | wzorzec błędów testów (tsc, vitest) dla migawki, żeby liczyć tylko nowe błędy |
| `pauza.py` | pauza ciężkiej pracy kolejki (np. na czas wdrożenia): `start --kto ... --powod ...`, `stop`, `stan` |
| `panel.py` | panel HTML `_logi\stan.html` (wiadra, paczki, historia 24 h); relay odświeża go automatycznie |
| `uzycie.py` | zestawienie użycia kolejki do `_logi\uzycie.md` |
| `przelacznik.py` | przełącza konto subskrypcji (`subskrypcja A|B|off`, `status`) |
| `probnik_appinfo.py` | diagnostyka: zapis procesów wokół zatrzymania usługi Windows Appinfo (tylko odczyt) |
| `brak_inline_style.mjs` | przykładowe polecenie bramki: brak atrybutów `style=` w zbudowanych plikach |
| `ustawienia.py` | ścieżki i zmienne środowiskowe (4.1) |

## 10. Dane i bezpieczeństwo

- Nie wysyłaj w paczkach sekretów (hasła, tokeny, klucze, pliki `.env`). `eksport.py` odmawia kopii repozytorium,
  w którym są pliki o nazwach typowych dla sekretów.
- Sieć tylko z `--siec` i tylko dla paczek bez repozytorium; instrukcja dla modelu ogranicza ją do odczytu publicznych stron.
- `pasy.json`, `wykonawcy.json`, foldery pasów i logi są w `.gitignore`.

## 11. Testy

```powershell
cd C:\kolejka\_narzedzia
python -I -m unittest discover -s tests
```
Testy pracują w katalogach tymczasowych i nie ruszają prawdziwej kolejki (pilnuje tego `tests\test_zzz_straznik_korzenia.py`).
Pełny przebieg trwa kilka–kilkanaście minut (testy bramki zakładają repozytoria git).

## Licencja

MIT, zob. plik `LICENSE`.
