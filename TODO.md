# Do zrobienia

## Szacowanie gazu: poziom „kocioł nie pracuje” (`p_baza`)

Stan (27.11.2026): `praca_grzejnika()` w `analityka/003_gas_usage.sql` liczy pole od **stałego**
poziomu `p_baza = −0,7 °C` (różnica grzejnik − kuchnia przy wyłączonym kotle), dobranego ręcznie
z 3 czystych pomiarów.

Co wiadomo:

- Dzienna mediana tego poziomu waha się od −0,6 do −1,0 °C (w ciepłe dni końca października
  do −1,1); w listopadzie zwykle −0,7…−0,8.
- Przesunięcie poziomu o 0,2 °C zmienia szacunek o ok. 7% (k częściowo to wyrównuje).
  Na 3 pomiarach najmniejszy błąd „zostaw jeden”: −0,7 (3,5%) i −0,8 (3,3%).
- Poziom liczony na bieżąco (mediana z chwil bez grzania w ostatnich 12–96 h) wypadł **gorzej**
  (błąd 5,6–9%) i nie działa przy dogrzewaniu bez przerwy dłużej niż dobę.

Do zrobienia, gdy w `gas_calibration` będzie ok. **5 czystych pomiarów** (najlepiej przy różnych
temperaturach na zewnątrz):

1. W `prezentacja/app_gaz.py` dobierać `p_baza` razem z k: siatka −0,4…−1,1 co 0,05, wybór
   najmniejszego błędu „zostaw jeden”. Poniżej 5 pomiarów zostaje −0,7, a obok pokazywać poziom
   wychodzący z danych.
2. Sprawdzić, czy poziom zależy od pogody (np. średnia dobowa `weather_eprz`); jeśli tak —
   uzależnić go od niej.
3. Zaktualizować `zuzycie_gazu/SPECYFIKACJA.md` (sekcje *Cechy* i *Modele*).

## Szacowanie gazu: intensywność pracy kotła (podtrzymanie vs nagrzewanie)

Stan (11.12.2026): model A (`k · pole`) zakłada stały mnożnik, a m³ na jednostkę pola rośnie
z mocą kotła. Na 6 czystych pomiarach:

| Pomiar | m³ / pole | m³ / h pracy | pole / h pracy |
|---|---|---|---|
| 2, 3, 4 — podtrzymanie (także przy ~0 °C na zewnątrz) | 0,096–0,102 | 0,12–0,15 | 1,2–1,6 °C |
| 5 — podtrzymanie w mrozy (~−5 °C) | 0,115 | 0,26 | 2,2 °C |
| 1 — nagrzewanie na przyjazd do 15 °C (1.11) | 0,099 | 0,43 | 4,3 °C |
| 6 — nagrzewanie mocno wychłodzonego domu (4.12) | **0,158** | **0,85** | 5,4 °C |

W pomiarze 6 model A zaniża o 5,5 m³ (26%), B i C też (−10,0 / −4,9 m³).

Co wiadomo od użytkownika (to klucz):

- Przy **podtrzymaniu** kaloryfery nie przekraczają ok. **30 °C**, nawet w silne mrozy —
  kocioł pracuje z małą mocą.
- Przy **nagrzewaniu** kaloryfery są **non-stop na 50 °C** — to maksimum ustawione w kotle,
  kocioł idzie blisko pełnej mocy (pomiar 6: ~0,85 m³/h ≈ 8,5 kW).
- Czujnik „Temp Grzejnik” mierzy powietrze przy jednym grzejniku w kuchni, nie wodę; przy dużej
  mocy jego różnica do kuchni przestaje rosnąć proporcjonalnie do mocy (reszta ciepła idzie do
  innych pokoi i w zimne mury), więc pole niedoszacowuje gazu.
- W pomiarze 6 był dodatkowo wyłączony grzejnik w zielonym pokoju — to powinno *obniżać*
  zużycie, więc nie tłumaczy zaniżenia.
- Pomiar 6 podnosi k z ~0,106 do ~0,117: poprawia pomiar 5, psuje 1 i 4 — mnożnik dla
  wszystkich trybów naraz jest kompromisem.

Do zrobienia, gdy będą 2–3 kolejne pomiary z nagrzewania (w notatce pomiaru zapisywać tryb
i nastawy kotła):

1. Cecha intensywności: np. pole / h pracy w okresie grzania albo czas, w którym różnica
   grzejnik − kuchnia przekracza próg odpowiadający „kaloryfery na 50 °C” (wyznaczyć z danych).
2. Model D: k zależne od intensywności (np. `k · pole + d · pole_intensywne`, gdzie
   `pole_intensywne` = część pola z chwil o dużej różnicy) albo osobne k dla podtrzymania
   i nagrzewania, z automatycznym rozpoznaniem trybu.
3. Porównać w tabeli „Czyste pomiary” (kolumny A/B/C + nowy D) i błędem „zostaw jeden”.
4. Zaktualizować `zuzycie_gazu/SPECYFIKACJA.md` (sekcje *Jeden mnożnik…*, *Cechy*, *Modele*);
   wynik przenieść też do `app_strata.py` (H dziedziczy błąd k).
