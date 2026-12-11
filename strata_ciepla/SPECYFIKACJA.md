# Współczynnik strat ciepła domu (H) — specyfikacja

Stan: **uzgodniona i zrealizowana** (`analityka/004_heat_loss.sql`, `prezentacja/app_strata.py`).
Odpowiedzi na obie rundy pytań są wpisane w treść, a ich skrót jest w sekcji *Decyzje*. Zmiany
wynikłe przy realizacji opisuje sekcja *Uwagi z realizacji*.

## Cel

Moduł pokazuje wykresy temperatur tak jak `prezentacja/app_echarts.py`. Użytkownik zaznacza na
wykresie fragment czasu i wybiera przełącznikiem tryb:

- **licz H** — współczynnik strat ciepła domu (W/K): ile watów dom traci na każdy stopień
  różnicy temperatur dom − zewnątrz. Okres ustalony: piec grzeje, temperatura w domu stoi.
- **licz τ** — stała czasowa domu (h). Okres stygnięcia: piec nie grzeje.

Użytkownik sam wie, który okres nadaje się do którego trybu; program tylko sprawdza warunki.

## Założenia

- Ogrzewany jest tylko parter; wszystkie czujniki grupy `mieszkanie` są na parterze.
- Strych nad parterem jest nieogrzewany (blaszany dach, temperatura bliska zewnętrznej), sufit
  parteru jest ocieplony — strych traktujemy jak „zewnątrz”. Piwnicy na razie nie modelujemy
  (TODO 2).
- W okresach pomiarowych dom jest pusty i nie ma innych źródeł ciepła niż kocioł gazowy
  (ludzie, gotowanie, kominek, piec węglowy). Słońca nie modelujemy.
- Pusty dom ⇒ nie ma zużycia ciepłej wody: **V_cwu = 0** domyślnie, z widocznym dopiskiem
  „Pusty dom: V_cwu = 0”.

## Fizyka

Ogólny bilans energii domu:

```
P = H · (T_dom − T_zew) + C · dT_dom/dt
```

Ciepło z pieca idzie na straty (pierwszy człon) i na nagrzanie albo ochłodzenie murów (drugi
człon). Z pojemnością cieplną C = τ · H (τ — stała czasowa domu, w godzinach):

```
P = H · [ (T_dom − T_zew) + τ · dT_dom/dt ]
```

Gdy dT_dom/dt = 0 (temperatura w domu stoi), człon z τ znika: `P = H · (T_dom − T_zew)`.

### Liczenie H dla okresu

Moc chwilowa pieca nie jest znana, znane (szacowane) jest zużycie gazu w całym okresie. Bilans
całkowany po okresie o długości t:

```
E = ∫ P dt = H · [ ∫ (T_dom − T_zew) dt  +  τ · (T_dom(koniec) − T_dom(początek)) ]
           = H · [ dT_sr · t  +  τ · ΔT_dom ]
```

gdzie:

- `E` — energia z gazu na ogrzewanie [kWh]: `(V_gaz − V_cwu) · 11,1 kWh/m³ (GAZ_KWH_NA_M3) · η`,
- `dT_sr` — średnia ważona czasem różnica `T_dom − T_zew` w okresie [K],
- `t` — długość okresu [h],
- `ΔT_dom` — różnica temperatury domu między końcem a początkiem okresu [K]. T_dom na granicy
  okresu to średnia ważona czasem z okna wyśrodkowanego na granicy, ± 1,5 h (stała
  `OKNO_GRANICY_H` w aplikacji); pojedyncze odczyty skaczą z cyklami pieca. Gdy poza
  zaznaczeniem nie ma danych (np. koniec = teraz), liczy się sama część okna z danymi, czyli
  wnętrze okresu.

Stąd (×1000, bo E w kWh, a H w W/K):

```
H     = 1000 · E / (dT_sr · t + τ · ΔT_dom)      ← wynik główny (z poprawką na nagrzanie murów)
H_bez = 1000 · E / (dT_sr · t)                   ← obok, mniejszym drukiem
```

Gdy warunek 4 (dryf) jest spełniony, obie wartości różnią się najwyżej o kilka procent. Duża
różnica od razu pokazuje, że okres nie był ustalony.

### Dane wejściowe i parametry

| Wielkość | Skąd |
|---|---|
| `T_dom` | średnia ze **stałego zestawu** czujników grupy `mieszkanie` (`sensor_groups`, bez „Temp Grzejnik”), z `sensor_readings_czyste` — zestaw niżej |
| `T_zew` | METAR Jasionka (`weather_eprz`), z `sensor_readings_czyste` |
| `V_gaz` | pole „V_gaz z licznika [m³]”, gdy wpisane; inaczej szacunek `k · pole`: `pole` z `praca_grzejnika()` dla okresu, `k` z modelu A w `app_gaz.py` (`Σ zużycie / Σ pole` aktywnych pomiarów z `gas_calibration`). Przy wyniku widać źródło (licznik / szacunek); przy liczniku obok szacunek dla porównania |
| `V_cwu` | parametr, domyślnie 0 (pusty dom) |
| `η` | parametr, sprawność kotła, domyślnie 0,9 |
| `τ` | parametr, domyślnie 150 h — spójne z pomiarami stygnięcia (w trybie τ — liczone) |

Średnie ważone czasem jak w `agreguj_wazona_czasem()` (odczyt ważny do następnego, najdłużej
15 min dla Tuya i 60 min dla METAR), liczone z surowych odczytów dla dokładnych granic okresu
(nie z 3-godzinnych `sensor_aggregates`, bo granice zaznaczenia są dowolne).

**Zestaw czujników T_dom.** Pokrycie (ułamek okresu z ważnym odczytem) liczone jest dla każdego
czujnika osobno. T_dom w okresie to średnia ze stałego zestawu czujników z pokryciem ≥ 90% — nie
z czujników ważnych w danej chwili, bo średnia skakałaby, gdy któryś wypada (np. zostaje tylko
najcieplejsza kuchnia). Czujnik poza zestawem → ostrzeżenie z jego nazwą; mniej niż połowa
czujników w zestawie → błąd. Okna na granicach i średnie godzinowe — z tego samego zestawu.
Godzina jest ważna, gdy każdy czujnik zestawu i T_zew pokrywają co najmniej połowę godziny.

Gdy okres nachodzi na czysty pomiar z `gas_calibration`, aplikacja pokazuje o tym informację
(z zakresem i zużyciem pomiaru), ale nie wpisuje go sama.

H dziedziczy błąd mnożnika k. Dlatego przy wyniku pokazujemy, z ilu czystych pomiarów
dopasowano k i jaki jest jego błąd walidacji „zostaw jeden” (jak w `app_gaz.py`). Mostki
(przerwy w danych grzejnika przyjęte linią prostą) i przerwy pominięte — ostrzeżenia jak
w `app_gaz.py`.

## Warunki dla H (czy okres nadaje się do liczenia H)

| # | Warunek | Próg | Gdy niespełniony |
|---|---|---|---|
| 1 | Długość okresu | t ≥ 24 h | **błąd** — nie liczymy |
| 2 | Pełne doby | t = wielokrotność 24 h ± 1 h, start i koniec o tej samej godzinie lokalnej (zmiana czasu wliczona) | ostrzeżenie (bez automatycznego zaokrąglania) |
| 3 | Różnica temperatur | dT_sr ≥ 3 K; przy 3 K ≤ dT_sr < 5 K dopisek „lepiej ≥ 5 K” | **błąd** — nie liczymy |
| 4 | Dryf temperatury w domu | τ · \|ΔT_dom\| / (dT_sr · t) ≤ 0,10 | ostrzeżenie — liczymy, wynik niepewny |
| 5 | Na zewnątrz zimniej niż w domu | T_zew < T_dom − 1 K przez ≥ 90% czasu | ostrzeżenie |
| 6 | Stabilna pogoda przed okresem | \|średnia T_zew z 24 h przed − średnia T_zew z okresu\| ≤ 4 K | ostrzeżenie |
| 7 | Gaz na ogrzewanie | V_gaz − V_cwu > 0 | **błąd** — nie liczymy |
| 8 | Pokrycie danymi | każdy czujnik mieszkania i T_zew mają ważny odczyt przez ≥ 90% okresu | ostrzeżenie (z nazwą czujnika); **błąd**, gdy w zestawie < połowa czujników |

Sens warunków:

1–2. Pełne doby wyrównują cykl dobowy (słońce, noc, rytm domu).
3. Przy małej różnicy temperatur błąd pomiaru i drobne zyski ciepła zjadają wynik.
4. Temperatura w domu na końcu niewiele różna od tej na początku — ciepło nie poszło w mury
   (z τ = 150 h dryf 0,5 K przy dT_sr = 15 K w 72 h daje 7%).
5. Gdy na zewnątrz bywa cieplej niż w domu, dom zyskuje ciepło zamiast tracić.
6. Po nagłej zmianie pogody mury jeszcze oddają albo chłoną ciepło (bezwładność), choć T_dom stoi.
7. Bez gazu na ogrzewanie nie ma czego dzielić.
8. Przy dużych dziurach w danych średnie opierają się na części okresu.

## Szacowanie τ

τ (stała czasowa domu, w godzinach) szacuje się z **okresu stygnięcia**, w którym piec nie grzeje.
Wtedy P = 0 i bilans upraszcza się do:

```
dT_dom/dt = −(1/τ) · (T_dom − T_zew)
```

Różnica dom − zewnątrz maleje wykładniczo: `T_dom − T_zew ~ e^(−t/τ)`.

### Odcięcie początku

Pierwsze godziny stygnięcia to szybkie stygnięcie samego powietrza, nie murów. Program liczy
τ dla odcięcia **N = 6, 8, 12, 18 i 24 h** od początku zaznaczenia i sam wybiera **N główne**:

- najmniejsze N, od którego τ się stabilizuje — zmiana τ (wersja dokładna) względem kolejnego
  wariantu **i** względem wariantu z największym N, obie ≤ 5%; pod uwagę brane są tylko
  warianty z τ i co najmniej 48 h danych po odcięciu (sama zmiana do kolejnego wariantu
  przepuszczała powolny, ale stały wzrost τ: 169 → 176 → 181 → 185 → 187 h);
- gdy stabilizacji nie ma — największe N z co najmniej 48 h danych po odcięciu, z ostrzeżeniem
  (warunek 3: widać dwie stałe czasowe, trzeba zaznaczyć dłuższe stygnięcie).

Obok τ głównego pokazywany jest zakres τ ze wszystkich wariantów z ≥ 48 h danych po odcięciu
(np. „181 h, zakres 169–187 h”). N główne można też wybrać ręcznie z listy (domyślnie „auto”). Odcięty kawałek jest pokazany na
wykresach na szaro. Wynik główny i warunki 4–8 dotyczą okresu po odcięciu N głównego.

### Wersja prosta (stała T_zew, wystarczą początek i koniec)

```
dT_start = T_dom_start  − T_zew_sr
dT_kon   = T_dom_koniec − T_zew_sr
τ = t / ln(dT_start / dT_kon)                    [h]
```

`T_zew_sr` — średnia ważona czasem T_zew w okresie, `t` — długość okresu w godzinach.

### Wersja dokładniejsza (dopasowanie krzywej, gdy T_zew się zmienia)

Na **średnich godzinowych** (ważonych czasem) T_dom symulowana jest godzina po godzinie od
pierwszej ważnej godziny po odcięciu N, ze zmierzoną T_zew:

```
T_sym[start] = T_start
T_sym[i+1]   = T_sym[i] − Δt/τ · (T_sym[i] − T_zew[i])      (Δt = 1 h; brak T_zew → ostatnia znana)
```

Dopasowywane są **dwa parametry: T_start i τ** — te, które minimalizują błąd RMS krzywej
względem zmierzonej T_dom we wszystkich ważnych godzinach (łącznie z pierwszą). Start od
zmierzonej T_dom był zbyt czuły na pojedynczy zaszumiony odczyt na starcie. Krzywa zależy od
T_start liniowo, więc dla danego τ najlepsze T_start wynika wprost z najmniejszych kwadratów;
τ szukane jest złotym podziałem w przedziale 20–1000 h (dokładność 0,01 h). Gdy wynik leży
przy końcu przedziału — ostrzeżenie (najlepsze τ może być poza nim, np. gdy T_dom prawie nie
spada).

Dawna regresja pochodnych (y_i = ΔT_dom/Δt na x_i = T_dom − T_zew) odpadła: przy spadku rzędu
0,05 K/h godzinowe pochodne to głównie szum czujników (R² ≈ 0,1 na prawdziwym stygnięciu).

Kontrola jakości: R² krzywej z dopasowanymi T_start i τ (względem średniej T_dom) i błąd RMS [K]. Do tego
wykresy: T_dom zmierzona i z modelu oraz ln(T_dom − T_zew) z prostą o nachyleniu −1/τ.

Obie wersje τ pokazywane obok siebie. **Wynikiem głównym jest wersja dokładna** (radzi sobie ze
zmienną T_zew), prosta jest kontrolą; wybór N głównego dotyczy wersji dokładnej, warunki 5–6
z definicji wersji prostej. Gdy obie wersje różnią się o ponad 15%: ostrzeżenie, jeśli T_zew
była stabilna (odchylenie standardowe średnich godzinowych T_zew po odcięciu ≤ 2 K), a przy
zmiennej T_zew tylko dopisek „wersja prosta niewiarygodna przy zmiennej T_zew” (wersja prosta
zakłada stałą T_zew).

### Warunki dla τ (czy okres nadaje się do liczenia τ)

| # | Warunek | Próg | Gdy niespełniony |
|---|---|---|---|
| 1 | Piec nie grzeje | `praca_grzejnika()` w całym zaznaczeniu (z odciętym początkiem): `czas_pracy_h = 0`, bez mostków | **błąd** |
| 2 | Dom równo nagrzany przed startem | rozrzut T_dom (max − min średnich godzinowych) ≤ 1 K w 48 h przed początkiem zaznaczenia; spełnione tylko dla ostatnich 24 h → liczymy z dopiskiem | ostrzeżenie |
| 3 | Stabilizacja τ | dla któregoś N zmiana τ względem kolejnego N i względem największego N ≤ 5% (warianty z ≥ 48 h po odcięciu) | ostrzeżenie — wzięte największe N z ≥ 48 h danych |
| 4 | Długość okresu (po odcięciu) | ≥ 48 h; 48–72 h → dopisek „lepiej ≥ 72 h” | **błąd** |
| 5 | Wystarczający spadek | ln(dT_start / dT_kon) ≥ 0,25 (np. różnica spadła z 9 do 7 K lub bardziej) | **błąd** |
| 6 | Różnica temperatur na końcu | dT_kon ≥ 3 K | **błąd** |
| 7 | Na zewnątrz zimniej niż w domu | T_zew < T_dom w każdej średniej godzinowej | ostrzeżenie |
| 8 | Kontrola jakości (wersja dokładna) | R² krzywej z modelu ≥ 0,9 | ostrzeżenie |
| 9 | Pokrycie danymi | jak warunek 8 dla H | ostrzeżenie |
| 10 | Zgodność wersji prostej i dokładnej (pokazywany przy różnicy > 15%) | różnica ≤ 15% | ostrzeżenie przy odch. std. T_zew ≤ 2 K, inaczej dopisek |
| 11 | Start krzywej | \|T_start dopasowane − zmierzona T_dom w pierwszej godzinie po odcięciu\| ≤ 0,5 K | ostrzeżenie |
| 12 | Dopasowanie krzywej | τ wewnątrz przedziału 20–1000 h (brak τ → **błąd**) | ostrzeżenie |

Sens warunków:

1. Każde grzanie zaniża tempo stygnięcia, więc τ wychodzi za duże.
2. Mury nagrzane równo z powietrzem — inaczej stygnięcie miesza dwie stałe czasowe. Przy
   τ ≈ 150 h mury potrzebują raczej 2 dób niż jednej.
3. Gdy τ wciąż rośnie z długością odcięcia, szybka część (powietrze) jeszcze trwa.
4–6. Przy krótkim okresie albo małym spadku ln(dT_start/dT_kon) jest bliski 0 i małe błędy
   pomiaru mocno zmieniają τ.
7. Gdy na zewnątrz jest cieplej, dom się nie wychładza zgodnie z modelem.
8. Rozrzut wokół krzywej oznacza, że model jednej stałej czasowej nie pasuje.
10. Przy stabilnej T_zew obie wersje powinny się zgadzać; przy zmiennej wersja prosta jest z
    założenia zgrubna.
11. Krzywa startująca daleko od pomiaru: na początku jeszcze trwa szybkie stygnięcie albo
    odczyt na starcie jest zaburzony.

Dawny warunek „brak dodatkowego ciepła” (pole „potwierdzam: pusty dom”) odpada — zgodnie
z *Założeniami* innych źródeł ciepła nie ma.

τ policzone w trybie τ nie jest zapisywane; w trybie H pole τ ma zawsze domyślnie 150 h
(użytkownik może wpisać wartość z trybu τ ręcznie).

## Aplikacja

- Flask, jeden plik `prezentacja/app_strata.py`, port **5005**, pozycja w `prezentacja/panel.py`
  (i w `pakiet/build.sh`).
- Wykresy jak w `app_echarts.py` (wspólne `STYL_WYKRESOW` / `WYKRESY_HTML` / `WYKRESY_JS` /
  `dane_wykresow()`), czyta tylko z Supabase, nigdy z Tuya; niczego nie zapisuje, ale czyta
  `gas_calibration`, więc używa klucza `service_role` (przez `app_gaz.py`).
- Zaznaczenie fragmentu czasu na wykresie (ECharts `brush` po osi czasu), przyciągane do pełnych
  godzin; obok pola od–do do poprawienia ręcznie. Przełącznik **licz H / licz τ**.
- Pola parametrów: τ (150 h), η (0,9), V_cwu (0), V_gaz z licznika (puste = szacunek) w trybie H;
  N główne w trybie τ (auto albo 6/8/12/18/24 h).
- Wynik H: duże H z poprawką, obok mniejszym drukiem H bez poprawki; składniki (t, dT_sr,
  ΔT_dom, E, V_gaz, pole, k, V_cwu z dopiskiem „Pusty dom: V_cwu = 0”); tabela warunków z
  wartością, progiem i statusem (OK / dopisek / ostrzeżenie / błąd).
- Wynik τ: obie wersje, zakres τ, T_start, τ dla N = 6/8/12/18/24, RMS i R² krzywej, wykresy krzywej z modelu
  i ln(T_dom − T_zew) z prostą, odcięty początek na szaro na wykresach, tabela warunków.
- Wyniki liczone na żywo, nic nie jest zapisywane.
- Statystyki z odczytów (całki, średnie, pokrycie, średnie godzinowe, dopasowanie τ do
  krzywej z modelu) w Postgresie — `analityka/004_heat_loss.sql`, funkcje `strata_ciepla_h()`
  i `strata_ciepla_tau()` wołane przez `rpc()`. Python dokłada gaz (`k` tym samym kodem co model A
  w `app_gaz.py`, `praca_grzejnika()` przez `app_gaz.cechy_zakresu()`), liczy z kilku liczb H
  i porównuje wartości z progami warunków (progi to stałe na początku `app_strata.py`).

## Decyzje (skrót odpowiedzi z pierwszej rundy)

1. Pełne doby: bez automatycznego zaokrąglania, tylko ostrzeżenie (warunek H 2).
2. V_gaz: szacunek `k · pole`; H dziedziczy błąd k (TODO 1).
3. V_cwu: domyślnie 0 z dopiskiem „Pusty dom: V_cwu = 0”.
4. τ w trybie H: parametr, domyślnie 150 h (pierwotnie 130 h, potem 170 h; obecna wartość
   to kompromis z pomiarów stygnięcia: grudzień 114 h — krótki okres, zaniżone; listopad
   191 h — zawyżone przez słońce, przy porównywalnej długości ok. 145 h. Do ponownego
   pomiaru na długim, pochmurnym stygnięciu. Na H wpływa mało, poprawka jest mała).
5. η: parametr, domyślnie 0,9.
6. Innych źródeł ciepła nie ma.
7. T_dom: średnia grupy `mieszkanie`; strych = „zewnątrz” (TODO 2).
8. Wyniki tylko na żywo (TODO 3).
9. Wynik główny H z poprawką τ, obok mniejszym drukiem H bez poprawki.
10. Odcięcie początku stygnięcia: warianty N = 6/8/12/18/24 h, N główne = najmniejsze, od którego
    τ się stabilizuje (≤ 5% względem kolejnego i względem największego N); bez stabilizacji
    największe N z ≥ 48 h danych, z ostrzeżeniem; obok τ zakres ze wszystkich wariantów; na
    szaro (pierwotnie N = 8 h z kontrolą N = 6 / 12, próg 15%).
11. Stała temperatura przed stygnięciem: 48 h, rozrzut ≤ 1 K; tylko 24 h → dopisek; gorzej →
    ostrzeżenie.
12. Krok w wersji dokładnej: x_i = średnia z obu końców kroku (nieaktualne — wersja dokładna
    to teraz dopasowanie krzywej, Uwagi z realizacji 1).
13. Tryb wybiera użytkownik przełącznikiem „licz H / licz τ” (TODO 4).
14. T_dom na granicy: średnia z okna ± 1,5 h (stała w aplikacji); zaznaczenie przyciągane do
    pełnych godzin; pełne doby z tolerancją ± 1 h według godziny lokalnej; błąd tylko przy t < 24 h.
15. Pole „V_gaz z licznika” zastępuje szacunek; źródło gazu widoczne przy wyniku; informacja,
    gdy okres nachodzi na czysty pomiar (bez podpowiadania wartości).
16. Pokrycie ≥ 90% liczone dla każdego czujnika; T_dom ze stałego zestawu; czujnik poza
    zestawem → ostrzeżenie z nazwą; < połowa czujników → błąd.
17. Wynik główny τ — wersja dokładna; prosta jako kontrola; różnica > 15% → ostrzeżenie.

## Uwagi z realizacji

1. **Wersja dokładna τ — dopasowanie krzywej zamiast regresji pochodnych.** Na prawdziwym
   stygnięciu (5.11 08:00 – 9.11 06:00, piec wyłączony) R² regresji pochodnych wyszło 0,09:
   godzinowe zmiany T_dom są małe (ok. −0,05…−0,07 K/h), a słońce co popołudnie podnosi T_dom
   o 1–1,5 K. Teraz τ jest dopasowywane do krzywej, a warunek 8 sprawdza R² tej krzywej.
   Najpierw krzywa startowała od zmierzonej T_dom (N = 8: τ = 149 h, R² 0,87; dla N = 6/8/12
   τ = 122/149/168 h — wynik mocno zależał od odczytu na starcie). Z dopasowanym T_start ten sam
   okres daje τ = 169/176/181/185/187 h dla N = 6/8/12/18/24. Zmiany do kolejnego wariantu
   (3,7/3,1/2,3/1,0%) są małe, ale τ stale rośnie: względem N = 24 różnica dla N = 6/8/12
   wynosi 9,5/6,1/3,3%. Ze stabilizacją liczoną też względem największego N: τ główne = 181 h
   przy N = 12, zakres 169–187 h; T_start 14,52 °C wobec zmierzonych 14,83 °C (dla N = 6 różnica
   1,8 K — początek to jeszcze szybkie stygnięcie). Wersja prosta 157 h (13%); przy N = 6 różnica
   22% przy odch. std. T_zew 3,8 K — dopisek, nie ostrzeżenie.
2. Δt w kroku przy krótszej ostatniej godzinie = odległość środków obu godzin.
3. Na wykresie ln(T_dom − T_zew) przy zmiennej T_zew punkty mocno falują (dobowy cykl T_zew,
   T_dom za nim nie nadąża) — prosta o nachyleniu −1/τ jest tam orientacyjna; lepiej ocenia model
   wykres krzywej.

## TODO (nie na teraz)

1. Zrobić więcej odczytów licznika gazu i wtedy zrezygnować z szacowania V_gaz przez k.
2. Opcjonalna seria T_piw (czujnik w piwnicy, dojdzie później). Docelowo model
   `P = H_zew · (T_dom − T_zew) + H_piw · (T_dom − T_piw)`. Dwóch niewiadomych nie da się
   wyznaczyć z jednego okresu — to regresja po wielu zapisanych okresach H (wymaga TODO 3).
   W trybie τ analogicznie dopasowanie krzywej z dwoma parametrami (a, b):
   `dT_dom/dt = −a · (T_dom − T_zew) − b · (T_dom − T_piw)`.
3. Zapisywać policzone okresy (historia, średnie H z wielu okresów), przy każdym okresie średnią
   prędkość wiatru i zachmurzenie z METAR oraz źródło gazu (licznik / szacunek); do mediany τ
   i regresji H domyślnie tylko wyniki z licznika. **Uwaga:** `archive_metar.py` archiwizuje dziś tylko
   temperaturę (`va_temperature`) — najpierw trzeba dodać do archiwizacji wiatr i zachmurzenie
   (i dociągnąć je wstecz).
4. Automatyczne wyszukiwanie w historii okresów spełniających warunki H lub τ.
