# Plany na później

## Skróty raportów rocznych po polsku (odłożone 26.12.2026)

Cel: w oknie „Ryzyka” krótki skrót po polsku dla spółek z sygnałów: czym się zajmuje, jak poszedł rok,
3–5 najważniejszych ryzyk, co nowego wobec poprzedniego roku.

**Krok 1. Adres e-mail dla SEC (robi właściciel)**
- Osobna skrzynka tylko do tego. Adres trafia do sekretu `SEC_EMAIL` na GitHubie
  (Settings → Secrets and variables → Actions). Hasła do skrzynki nigdzie nie podawać.
- Powód: `www.sec.gov` odmawia programom, które nie podają kontaktu („Undeclared Automated Tool”).
- Potem sprawdzić na kilku raportach, czy SEC z tym adresem wydaje ich treść. Jeśli nie, plan odpada.

**Krok 2. Kto pisze skróty**
- Wybrany kierunek: Claude w ramach abonamentu, z zaplanowanego zadania raz dziennie, bez dodatkowych opłat.
- Na początek ok. 5 raportów dziennie, żeby nie zużyć limitu, potem tylko nowe spółki z sygnałów i nowe raporty.
- Osobne płatne konto AI (`ANTHROPIC_API_KEY`) tylko wtedy, gdyby abonament nie wystarczył.

**Przed uruchomieniem zapytać właściciela o zgodę** na codzienne zadanie i na wgrywanie skrótów na stronę.
Najpierw pokazać skrót jednej spółki.

Co już działa bez tego (v25.3): ostrzeżenia z raportów rocznych wyszukiwane po konkretnych zdaniach,
porównanie z poprzednim rokiem i rok w skrócie z liczb.

## Szukanie wzorów w danych (26.12.2026)

Próba: ok. 2750 spółek, 5 lat, 56 cech, 5919 układów par, osobny okres do szukania i do sprawdzenia; na końcu dokładne zasady Żółwi
na dziennych notowaniach (66,934 wybicia 20-dniowe i 33,367 wybić 55-dniowych). Bez kosztów, tylko spółki notowane dzisiaj.

- Rosnąca firma (zysk, sprzedaż i marża rosną, akcji nie przybywa; górne 20%): 55 dni +0.14 R (2023 +0.21, 2024 +0.24, 2025 +0.13, 2026 +0.03),
  20 dni +0.08 R (2026: -0.02). Przewaga słabnie, więc na razie tylko obserwować, nie zmieniać sygnałów.
- Branże: na 5 latach brak wyraźnej różnicy. Wynik „najsłabsze branże pomagały” pochodził głównie z 2026 roku.
- Zmienność dobrze przewiduje duży spadek (25% w 13 tygodni: 34-37% wobec 2-3%), ale nie wynik w R, bo stop 2N już ją uwzględnia.
- Nie powtórzyły się: rozpęd, szczyt z 52 tygodni, wolumen, skoki i luki, dzień tygodnia, pary cech, model łączący wszystkie cechy.
