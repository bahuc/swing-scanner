# Swing Scanner v5 – wersja na telefon (Firebase + GitHub + Netlify)

## Jak to działa
1. **GitHub Actions** (darmowy zegar w chmurze) co ok. 30 minut w czasie sesji USA uruchamia skaner i raz dziennie po zamknięciu sesji robi pełne skanowanie całego rynku.
2. Skaner zapisuje wyniki w **Firebase Realtime Database** (Twój istniejący projekt od gry wystarczy).
3. **Strona na Netlify** (folder `web`) czyta wyniki z Firebase. Na telefonie otwierasz adres i wybierasz „Dodaj do ekranu głównego" – działa jak aplikacja.

Nie instalujesz Pythona. Wszystko robisz w przeglądarce. Całość zajmie ok. 30–40 minut, jednorazowo.

---

## Krok 1. Firebase (ok. 10 minut)

**1a. Włącz Realtime Database.**
Firebase Console → wybierz swój projekt → *Build* → *Realtime Database* → *Create database*. Lokalizację zostaw domyślną, tryb zacznij jako **zablokowany** (locked mode). Jeśli baza już u Ciebie jest (np. z gry), pomiń ten punkt.

**1b. Skopiuj adres bazy.**
Na górze zakładki *Data* jest adres, np. `https://twoj-projekt-default-rtdb.firebaseio.com` (albo `...europe-west1.firebasedatabase.app`). Zapisz go, to będzie `FIREBASE_DB_URL`.

**1c. Dodaj regułę odczytu dla wyników skanera.**
Zakładka *Rules*. **Nie kasuj istniejących reguł gry.** Do środka obiektu `"rules"` dopisz tylko ten fragment (z przecinkiem, jeśli po nim coś stoi):

```json
"swing": { ".read": true, ".write": false }
```

Efekt: każdy, kto zna adres bazy, może *czytać* wyniki skanera (to tylko dane giełdowe), a zapisywać może wyłącznie skaner. Kliknij *Publish*.

**1d. Pobierz klucz konta usługi.**
Koło zębate przy „Project Overview" → *Project settings* → zakładka *Service accounts* → **Generate new private key** → zapisze się plik `.json`. To jest hasło skanera do zapisu. **Nigdy nie wysyłaj go nikomu (mnie też) i nie wrzucaj do repozytorium**. Wklejasz go tylko do sekretów GitHuba w kroku 2.

---

## Krok 2. GitHub (ok. 15 minut)

**2a. Konto.** Załóż darmowe konto na github.com.

**2b. Repozytorium.** *New repository* → nazwa np. `swing-scanner` → zaznacz **Public** (wtedy minuty Actions są darmowe) → *Create repository*.

**2c. Wgraj pliki.** W repozytorium: *Add file → Upload files* i przeciągnij **zawartość** rozpakowanego folderu (foldery `scanner`, `web`, plik `INSTRUKCJA_v5.md` itd.) → *Commit changes*.

**Ważne: folder `.github`.** Na Macu jest ukryty (Cmd+Shift+. pokazuje ukryte pliki). Jeśli nie możesz go przeciągnąć, zrób to ręcznie: *Add file → Create new file* → w polu nazwy wpisz dokładnie `.github/workflows/scan.yml` (ukośniki same utworzą foldery) → wklej całą zawartość pliku `workflow_scan_yml_KOPIA.txt` → *Commit changes*.

**2d. Dodaj dwa sekrety.** Repozytorium → *Settings* → *Secrets and variables* → *Actions* → *New repository secret*:
- nazwa `FIREBASE_DB_URL` → wartość: adres bazy z kroku 1b,
- nazwa `FIREBASE_SERVICE_ACCOUNT` → wartość: **cała zawartość** pliku `.json` z kroku 1d (otwórz w Notatniku, zaznacz wszystko, wklej).

**2e. Pierwsze uruchomienie.** Zakładka *Actions* → po lewej *Swing Scanner* → *Run workflow* → tryb **full** → *Run workflow*. Pierwsze pełne skanowanie trwa kilkanaście minut. Zielony znaczek = gotowe. Czerwony = kliknij uruchomienie i wklej mi komunikat błędu z logu (klucze są w nim automatycznie zasłonięte).

Potem skaner działa sam: co 30 minut w czasie sesji USA oraz pełne skanowanie po jej zamknięciu.

---

## Krok 3. Strona na Netlify (ok. 5 minut)

1. Otwórz plik `web/config.js` w Notatniku i wpisz adres bazy:
   `window.SWING_DB_URL = "https://twoj-projekt-default-rtdb.firebaseio.com";`
   (Jeśli zostawisz puste, strona zapyta o adres przy pierwszym otwarciu.)
2. Wejdź na app.netlify.com/drop i przeciągnij **folder `web`**. Dostaniesz adres strony.
3. Na telefonie otwórz ten adres. **iPhone:** Safari → Udostępnij → *Dodaj do ekranu początkowego*. **Android:** Chrome → menu ⋮ → *Zainstaluj aplikację*.

Uwaga: każde wgranie strony na Netlify kosztuje kredyty z darmowego limitu, ale robisz to tylko raz. Dane odświeżają się przez Firebase, bez ponownego wgrywania strony.

---

## Jak tego używać
- Strona sprawdza bazę co minutę i przy powrocie do aplikacji. Przycisk **Sprawdź teraz** wymusza odczyt.
- Na telefonie: karty spółek, dotknięcie otwiera szczegóły (wykres ceny, wolumen, sygnały, kalkulator pozycji). **Filtry** są pod przyciskiem u góry, a sortowanie w polu „Sortuj".
- Ręczne odświeżenie w dowolnym momencie: GitHub → Actions → *Run workflow* (tryb `quick`). To da się zrobić z aplikacji GitHub na telefonie.
- Pełne skanowanie całego rynku robi się raz dziennie po sesji. W ciągu dnia tryb szybki odświeża kandydatów z poprzedniego wyniku plus to, co aktualnie jest na topie na Reddit/StockTwits/Yahoo. Spółka, która wystrzeli dopiero w ciągu dnia i nie ma jeszcze social, pojawi się po wieczornym pełnym skanie.

## Aktualność danych
Ceny z Yahoo mają ok. 15 minut opóźnienia. W trakcie sesji skaner liczy cenę i wolumen z ostatniej zakończonej sesji (dzisiejsza świeca jest niepełna), a dane social są na bieżąco. To narzędzie do swing tradingu, nie do intraday.

## Limity i pułapki
- **Publiczne repozytorium + darmowe minuty.** Zalecam repozytorium publiczne (nie zawiera żadnych sekretów, one siedzą w ustawieniach). W prywatnym darmowy limit to 2000 minut miesięcznie i przy tej częstotliwości mógłby się skończyć.
- **Wyłączanie harmonogramu po 60 dniach.** W publicznym repozytorium GitHub wyłącza zaplanowane uruchomienia, jeśli przez 60 dni nic się w nim nie działo. Jeśli wyniki przestaną się odświeżać: Actions → włącz workflow ponownie (albo zrób dowolną drobną zmianę w repozytorium).
- **Opóźnienia zegara.** GitHub potrafi opóźnić uruchomienie zaplanowane na pełną/półgodzinę o kilkanaście minut.
- **Yahoo może blokować serwery w chmurze.** To nieoficjalne, darmowe źródło. Jeśli w logu zobaczysz masowe błędy pobierania cen (np. „rate limited"), daj znać, przełączę ceny na inne źródło.
- **Klucze.** Klucz konta usługi trzymaj tylko w sekretach GitHuba. Jeśli kiedyś trafi w niepowołane ręce: Firebase → Service accounts → usuń klucz i wygeneruj nowy.

## Rozwiązywanie problemów
| Objaw | Co zrobić |
|---|---|
| Strona: „Baza jest pusta" | Uruchom workflow ręcznie (krok 2e) i poczekaj na zielony znaczek |
| Strona: „Nie udało się połączyć z bazą" | Sprawdź adres w `config.js` i regułę `"swing": {".read": true}` w Firebase |
| Workflow czerwony: „Brak zmiennej…" | Sekret ma inną nazwę niż `FIREBASE_DB_URL` / `FIREBASE_SERVICE_ACCOUNT` |
| Workflow czerwony: „nie udało się zalogować" | W sekrecie jest niepełny plik JSON, wklej całość od `{` do `}` |
| Workflow czerwony: „zapis do /swing nieudany" | Adres bazy nie pasuje do projektu, z którego jest klucz |
| Dane stoją w miejscu | Sprawdź w *Actions*, czy workflow nie jest wyłączony (60 dni) |

## Opcjonalnie: na komputerze
Folder `scanner` zawiera też wersję lokalną (wymaga Pythona): `START_Windows_v5.bat` albo `START_Mac_Linux_v5.command` otwiera stronę na żywo z przyciskiem „Odśwież dane", jak w v4.

## Nie jest to rekomendacja
Skaner to filtr do generowania pomysłów, nie doradztwo inwestycyjne. Rosnący wolumen i hype często oznaczają, że ruch już się zaczął albo że to „pump". Każdego kandydata sprawdź sam: wykres, katalizator, płynność, plan wyjścia.
