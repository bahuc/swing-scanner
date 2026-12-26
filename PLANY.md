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
