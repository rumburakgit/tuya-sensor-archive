-- ==================================================
-- Warstwa analityczna: współczynnik strat ciepła domu (H) i stała czasowa (τ)
-- ==================================================
--
-- Wdrożenie: wkleić całość w Supabase -> SQL Editor i uruchomić
-- (po 000_sensor_exclusions.sql i 001_sensor_aggregates.sql — potrzebny
-- widok sensor_readings_czyste i tabela sensor_groups). Skrypt można
-- uruchamiać wielokrotnie (create or replace).
--
-- Opis: strata_ciepla/SPECYFIKACJA.md. Funkcje niczego nie zapisują:
-- liczą z odczytów statystyki temperatur dla zaznaczonego okresu (średnie
-- ważone czasem, pokrycie danymi, średnie godzinowe, τ dopasowane do krzywej stygnięcia).
-- Aplikacja prezentacja/app_strata.py dokłada gaz (k · pole albo licznik),
-- liczy z nich H i porównuje wyniki z progami warunków.
--
-- Średnie ważone czasem jak w agreguj_wazona_czasem(): każdy odczyt
-- obowiązuje do następnego, ale nie dłużej niż p_waznosc (Tuya 15 min,
-- METAR 60 min).
--
-- T_dom = średnia ze STAŁEGO zestawu czujników grupy: tych, które mają
-- ważny odczyt przez co najmniej p_pokrycie_min (90%) zaznaczonego okresu.
-- Średnia z czujników dostępnych w danej chwili skakałaby, gdy któryś
-- wypada (np. zostaje tylko najcieplejsza kuchnia).


-- --------------------------------------------------
-- 1. Średnie ważone czasem w dowolnych oknach
-- --------------------------------------------------

-- Dla każdego okna [p_poczatki[i], p_konce[i]) i każdego czujnika:
-- średnia ważona czasem i liczba sekund okna pokrytych ważnym odczytem.
-- Bez danych: srednia = null, pokrycie_s = 0. Do kilku okien naraz
-- (cały okres, okno na granicy, doba przed okresem).
create or replace function public.srednie_w_oknach(
    p_device_ids text[],
    p_waznosc interval,
    p_poczatki timestamptz[],
    p_konce timestamptz[]
)
returns table (
    nr integer,
    device_id text,
    srednia float8,
    pokrycie_s float8
)
language sql
stable
set search_path = public
as $$
with
okna as (
    select o.nr::integer as nr, o.od, o.do_
    from unnest(p_poczatki, p_konce) with ordinality as o(od, do_, nr)
),
zakres as (
    select min(od) as od, max(do_) as do_ from okna
),
odczyty as (
    select
        r.device_id,
        r.measured_at as od,
        least(
            coalesce(
                lead(r.measured_at) over (partition by r.device_id order by r.event_time_ms),
                r.measured_at + p_waznosc
            ),
            r.measured_at + p_waznosc
        ) as do_,
        r.value::float8 as v
    from sensor_readings_czyste r, zakres z
    where r.device_id = any(p_device_ids)
      and r.code = 'va_temperature'
      and r.measured_at >= z.od - p_waznosc
      and r.measured_at < z.do_
),
odcinki as (
    select
        o.nr,
        r.device_id,
        r.v,
        extract(epoch from least(r.do_, o.do_) - greatest(r.od, o.od))::float8 as sek
    from okna o
    join odczyty r
      on r.od < o.do_
     and r.do_ > o.od
)
select
    o.nr,
    d.device_id,
    sum(s.v * s.sek) / nullif(sum(s.sek), 0) as srednia,
    coalesce(sum(s.sek), 0) as pokrycie_s
from okna o
cross join unnest(p_device_ids) as d(device_id)
left join odcinki s
  on s.nr = o.nr
 and s.device_id = d.device_id
 and s.sek > 0
group by o.nr, d.device_id;
$$;


-- --------------------------------------------------
-- 2. Średnie ważone czasem w kolejnych krokach (np. godzinach)
-- --------------------------------------------------

-- Dzieli [p_od, p_do) na kroki p_krok liczone od p_od (ostatni może być
-- krótszy) i dla każdego kroku i czujnika zwraca średnią i pokrycie.
-- Odczyt przypisywany jest wprost do kroków, które przecina, więc długie
-- okresy liczą się szybko.
create or replace function public.srednie_w_krokach(
    p_device_ids text[],
    p_waznosc interval,
    p_od timestamptz,
    p_do timestamptz,
    p_krok interval default interval '1 hour'
)
returns table (
    nr integer,
    poczatek timestamptz,
    koniec timestamptz,
    device_id text,
    srednia float8,
    pokrycie_s float8
)
language sql
stable
set search_path = public
as $$
with
stale as (
    select extract(epoch from p_krok)::float8 as krok_s
),
kroki as (
    select
        n as nr,
        p_od + n * p_krok as poczatek,
        least(p_od + (n + 1) * p_krok, p_do) as koniec
    from stale,
        generate_series(
            0,
            ceil(extract(epoch from p_do - p_od)::float8 / stale.krok_s)::integer - 1
        ) as n
),
odczyty as (
    select
        r.device_id,
        r.measured_at as od,
        least(
            coalesce(
                lead(r.measured_at) over (partition by r.device_id order by r.event_time_ms),
                r.measured_at + p_waznosc
            ),
            r.measured_at + p_waznosc
        ) as do_,
        r.value::float8 as v
    from sensor_readings_czyste r
    where r.device_id = any(p_device_ids)
      and r.code = 'va_temperature'
      and r.measured_at >= p_od - p_waznosc
      and r.measured_at < p_do
),
odcinki as (
    select
        n as nr,
        r.device_id,
        r.v,
        extract(epoch from
            least(r.do_, p_od + (n + 1) * p_krok, p_do)
          - greatest(r.od, p_od + n * p_krok)
        )::float8 as sek
    from odczyty r
    cross join stale
    cross join lateral generate_series(
        greatest(0, floor(extract(epoch from r.od - p_od)::float8 / stale.krok_s))::integer,
        floor(extract(epoch from r.do_ - p_od)::float8 / stale.krok_s)::integer
    ) as n
)
select
    k.nr,
    k.poczatek,
    k.koniec,
    d.device_id,
    sum(s.v * s.sek) / nullif(sum(s.sek), 0) as srednia,
    coalesce(sum(s.sek), 0) as pokrycie_s
from kroki k
cross join unnest(p_device_ids) as d(device_id)
left join odcinki s
  on s.nr = k.nr
 and s.device_id = d.device_id
 and s.sek > 0
group by k.nr, k.poczatek, k.koniec, d.device_id;
$$;


-- --------------------------------------------------
-- 3. Szereg godzinowy T_dom i T_zew
-- --------------------------------------------------

-- Godziny od p_od do p_do: T_dom = średnia z zestawu czujników p_zestaw,
-- T_zew = średnia czujnika p_zew. Godzina jest WAŻNA, gdy każdy czujnik
-- zestawu i czujnik zewnętrzny pokrywają co najmniej połowę jej długości
-- (inaczej średnia zestawu skakałaby jak przy wypadającym czujniku).
create or replace function public.szereg_godzinowy_strat(
    p_zestaw text[],
    p_zew text,
    p_od timestamptz,
    p_do timestamptz,
    p_waznosc_dom interval default interval '15 minutes',
    p_waznosc_zew interval default interval '60 minutes'
)
returns table (
    nr integer,
    poczatek timestamptz,
    dlugosc_h float8,
    t_dom float8,
    t_zew float8,
    wazna boolean
)
language sql
stable
set search_path = public
as $$
with
dom as (
    select
        s.nr,
        min(s.poczatek) as poczatek,
        extract(epoch from min(s.koniec) - min(s.poczatek))::float8 as dlugosc_s,
        avg(s.srednia) as t_dom,
        min(s.pokrycie_s) as min_pokrycie_s
    from srednie_w_krokach(p_zestaw, p_waznosc_dom, p_od, p_do) s
    group by s.nr
),
zew as (
    select s.nr, s.srednia as t_zew, s.pokrycie_s
    from srednie_w_krokach(array[p_zew], p_waznosc_zew, p_od, p_do) s
)
select
    d.nr,
    d.poczatek,
    d.dlugosc_s / 3600.0 as dlugosc_h,
    d.t_dom,
    z.t_zew,
    cardinality(p_zestaw) > 0
        and d.min_pokrycie_s >= 0.5 * d.dlugosc_s
        and z.pokrycie_s >= 0.5 * d.dlugosc_s
        and d.t_dom is not null
        and z.t_zew is not null as wazna
from dom d
join zew z on z.nr = d.nr
order by d.nr;
$$;


-- --------------------------------------------------
-- 4. Czujniki grupy i ich zestaw dla okresu
-- --------------------------------------------------

-- Średnia i pokrycie (ułamek 0–1) każdego czujnika grupy w [p_od, p_do);
-- w_zestawie = pokrycie >= p_pokrycie_min.
create or replace function public.czujniki_okresu_strat(
    p_grupa text,
    p_od timestamptz,
    p_do timestamptz,
    p_pokrycie_min float8 default 0.9,
    p_waznosc interval default interval '15 minutes'
)
returns table (
    device_id text,
    srednia float8,
    pokrycie float8,
    w_zestawie boolean
)
language sql
stable
set search_path = public
as $$
select
    s.device_id,
    s.srednia,
    s.pokrycie_s / extract(epoch from p_do - p_od)::float8 as pokrycie,
    s.pokrycie_s / extract(epoch from p_do - p_od)::float8 >= p_pokrycie_min as w_zestawie
from srednie_w_oknach(
    array(select g.device_id from sensor_groups g where g.grupa = p_grupa order by g.device_id),
    p_waznosc,
    array[p_od],
    array[p_do]
) s
order by s.device_id;
$$;


-- --------------------------------------------------
-- 5. Statystyki okresu do liczenia H
-- --------------------------------------------------

-- Zwraca jsonb:
--   czujniki         [{device_id, srednia, pokrycie, w_zestawie}]
--   t_h              długość okresu [h]
--   t_dom_sr         średnia zestawu czujników w okresie
--   t_zew_sr, pokrycie_zew
--   dt_sr            t_dom_sr − t_zew_sr
--   t_dom_poczatek, t_dom_koniec  T_dom na granicach: średnia ważona czasem
--                    z okna granica ± p_okno (gdy poza zaznaczeniem nie ma
--                    danych, liczy się sama część okna z danymi, czyli wnętrze
--                    okresu); czujniki_poczatek/_koniec = ile czujników
--                    zestawu miało dane w oknie
--   dt_dom           t_dom_koniec − t_dom_poczatek
--   t_zew_przed, pokrycie_zew_przed  T_zew w dobie przed okresem
--   godziny, godziny_wazne, udzial_zimniej  udział czasu ważnych godzin,
--                    w których T_zew < T_dom − p_margines
create or replace function public.strata_ciepla_h(
    p_od timestamptz,
    p_do timestamptz,
    p_okno interval default interval '90 minutes',
    p_pokrycie_min float8 default 0.9,
    p_margines float8 default 1.0,
    p_grupa text default 'mieszkanie',
    p_zew text default 'weather_eprz'
)
returns jsonb
language plpgsql
stable
set search_path = public
as $$
declare
    v_t_s float8 := extract(epoch from p_do - p_od)::float8;
    v_czujniki jsonb;
    v_zestaw text[];
    v_t_dom_sr float8;
    v_zew record;
    v_przed record;
    v_granice record;
    v_godz record;
begin
    if p_do <= p_od then
        raise exception 'koniec okresu musi być po początku';
    end if;

    select
        coalesce(jsonb_agg(to_jsonb(c) order by c.device_id), '[]'::jsonb),
        array_remove(array_agg(case when c.w_zestawie then c.device_id end order by c.device_id), null),
        avg(c.srednia) filter (where c.w_zestawie)
    into v_czujniki, v_zestaw, v_t_dom_sr
    from czujniki_okresu_strat(p_grupa, p_od, p_do, p_pokrycie_min) c;

    select
        max(s.srednia) filter (where s.nr = 1) as t_zew_sr,
        max(s.pokrycie_s) filter (where s.nr = 1) / v_t_s as pokrycie_zew,
        max(s.srednia) filter (where s.nr = 2) as t_zew_przed,
        max(s.pokrycie_s) filter (where s.nr = 2) / 86400.0 as pokrycie_zew_przed
    into v_zew
    from srednie_w_oknach(
        array[p_zew], interval '60 minutes',
        array[p_od, p_od - interval '24 hours'],
        array[p_do, p_od]
    ) s;

    select
        avg(s.srednia) filter (where s.nr = 1) as t_dom_poczatek,
        count(s.srednia) filter (where s.nr = 1) as czujniki_poczatek,
        avg(s.srednia) filter (where s.nr = 2) as t_dom_koniec,
        count(s.srednia) filter (where s.nr = 2) as czujniki_koniec
    into v_granice
    from srednie_w_oknach(
        v_zestaw, interval '15 minutes',
        array[p_od - p_okno, p_do - p_okno],
        array[p_od + p_okno, p_do + p_okno]
    ) s;

    select
        count(*) as godziny,
        count(*) filter (where g.wazna) as godziny_wazne,
        sum(g.dlugosc_h) filter (where g.wazna and g.t_zew < g.t_dom - p_margines)
            / nullif(sum(g.dlugosc_h) filter (where g.wazna), 0) as udzial_zimniej
    into v_godz
    from szereg_godzinowy_strat(v_zestaw, p_zew, p_od, p_do) g;

    return jsonb_build_object(
        'czujniki', v_czujniki,
        't_h', v_t_s / 3600.0,
        't_dom_sr', v_t_dom_sr,
        't_zew_sr', v_zew.t_zew_sr,
        'pokrycie_zew', v_zew.pokrycie_zew,
        'dt_sr', v_t_dom_sr - v_zew.t_zew_sr,
        't_dom_poczatek', v_granice.t_dom_poczatek,
        'czujniki_poczatek', v_granice.czujniki_poczatek,
        't_dom_koniec', v_granice.t_dom_koniec,
        'czujniki_koniec', v_granice.czujniki_koniec,
        'dt_dom', v_granice.t_dom_koniec - v_granice.t_dom_poczatek,
        't_zew_przed', v_zew.t_zew_przed,
        'pokrycie_zew_przed', v_zew.pokrycie_zew_przed,
        'godziny', v_godz.godziny,
        'godziny_wazne', v_godz.godziny_wazne,
        'udzial_zimniej', v_godz.udzial_zimniej
    );
end;
$$;


-- --------------------------------------------------
-- 6. Krzywa stygnięcia z modelu i dopasowanie τ
-- --------------------------------------------------

-- Poprzednia wersja (start z pomiaru, jeden parametr) miała inne sygnatury.
drop function if exists public.symuluj_stygniecie(float8[], float8[], float8[], float8);
drop function if exists public.rms_krzywej(float8[], float8[], float8[], boolean[], float8);
drop function if exists public.dopasuj_tau_krzywej(jsonb, integer, float8, float8, float8);
drop function if exists public.krzywa_stygniecia(jsonb, integer, float8);

-- Symuluje T_dom godzina po godzinie (krok Eulera) od p_t_start:
--     T_sym[i+1] = T_sym[i] − Δt/τ · (T_sym[i] − T_zew[i])
-- Δt = odległość środków kolejnych godzin; brak T_zew w godzinie → ostatnia
-- znana. Tablice to kolejne godziny (bez dziur w numeracji).
create or replace function public.symuluj_stygniecie(
    p_dlugosc float8[],
    p_t_zew float8[],
    p_tau float8,
    p_t_start float8
)
returns float8[]
language plpgsql
immutable
set search_path = public
as $$
declare
    v_sym float8[] := array[p_t_start];
    v_zew float8 := p_t_zew[1];
    v_dt float8;
begin
    for i in 2..coalesce(array_length(p_dlugosc, 1), 0) loop
        v_dt := (p_dlugosc[i - 1] + p_dlugosc[i]) / 2;
        v_sym := v_sym || (v_sym[i - 1] - v_dt / p_tau * (v_sym[i - 1] - v_zew));
        v_zew := coalesce(p_t_zew[i], v_zew);
    end loop;
    return v_sym;
end;
$$;


-- Dla danego τ: najlepsza temperatura startowa i błąd RMS krzywej względem
-- zmierzonej T_dom w ważnych godzinach. Krzywa zależy od T_start liniowo:
-- T_sym[i] = T_start · c[i] + d[i] (d — krzywa od 0, c[i] = Π(1 − Δt/τ)), więc
-- T_start wynika wprost z najmniejszych kwadratów. Jedno przejście, same sumy:
--     T_start = Σ c·r / Σ c²,  r = T_dom − d,  Σ błąd² = Σ r² − (Σ c·r)² / Σ c²
create or replace function public.blad_krzywej(
    p_dlugosc float8[],
    p_t_dom float8[],
    p_t_zew float8[],
    p_wazna boolean[],
    p_tau float8,
    out t_start float8,
    out rmse float8
)
language plpgsql
immutable
set search_path = public
as $$
declare
    v_c float8 := 1;
    v_d float8 := 0;
    v_zew float8 := p_t_zew[1];
    v_k float8;
    v_r float8;
    v_scc float8 := 0;
    v_scr float8 := 0;
    v_srr float8 := 0;
    v_n integer := 0;
begin
    for i in 1..coalesce(array_length(p_dlugosc, 1), 0) loop
        if i > 1 then
            v_k := (p_dlugosc[i - 1] + p_dlugosc[i]) / 2 / p_tau;
            v_d := v_d - v_k * (v_d - v_zew);
            v_c := v_c * (1 - v_k);
            v_zew := coalesce(p_t_zew[i], v_zew);
        end if;
        if p_wazna[i] and p_t_dom[i] is not null then
            v_r := p_t_dom[i] - v_d;
            v_scc := v_scc + v_c * v_c;
            v_scr := v_scr + v_c * v_r;
            v_srr := v_srr + v_r * v_r;
            v_n := v_n + 1;
        end if;
    end loop;

    if v_n = 0 or v_scc = 0 then
        return;
    end if;
    t_start := v_scr / v_scc;
    rmse := sqrt(greatest(v_srr - v_scr * v_scr / v_scc, 0) / v_n);
end;
$$;


-- Godziny od pierwszej ważnej godziny h >= p_od_h, jako tablice.
create or replace function public.godziny_stygniecia(
    p_godziny jsonb,
    p_od_h integer,
    out h integer[],
    out dlugosc float8[],
    out t_dom float8[],
    out t_zew float8[],
    out wazna boolean[]
)
language sql
immutable
set search_path = public
as $$
select
    array_agg(g.h order by g.h),
    array_agg(g.dlugosc_h order by g.h),
    array_agg(g.t_dom order by g.h),
    array_agg(g.t_zew order by g.h),
    array_agg(g.wazna order by g.h)
from jsonb_to_recordset(p_godziny)
    as g(h integer, dlugosc_h float8, t_dom float8, t_zew float8, wazna boolean)
where g.h >= (
    select min(y.h)
    from jsonb_to_recordset(p_godziny) as y(h integer, wazna boolean)
    where y.h >= p_od_h and y.wazna
);
$$;


-- Krzywa z modelu od pierwszej ważnej godziny h >= p_od_h dla τ i T_start.
-- p_godziny w kształcie pola 'godziny' z strata_ciepla_tau.
create or replace function public.krzywa_stygniecia(
    p_godziny jsonb,
    p_od_h integer,
    p_tau float8,
    p_t_start float8
)
returns table (
    h integer,
    t_dom float8,
    t_sym float8,
    wazna boolean
)
language sql
immutable
set search_path = public
as $$
select u.h, u.t_dom, u.t_sym, u.wazna
from godziny_stygniecia(p_godziny, p_od_h) g
cross join lateral unnest(
    g.h, g.t_dom, symuluj_stygniecie(g.dlugosc, g.t_zew, p_tau, p_t_start), g.wazna
) as u(h, t_dom, t_sym, wazna)
where p_tau > 0 and p_t_start is not null
order by u.h;
$$;


-- Wersja dokładna τ: dwa parametry (T_start, τ) minimalizujące błąd RMS
-- krzywej z modelu względem zmierzonej T_dom w ważnych godzinach. τ szukane
-- złotym podziałem w [p_tau_min, p_tau_max] h, T_start dla każdego τ wprost
-- (blad_krzywej). Pojedynczy zaszumiony odczyt na starcie nie przesuwa wtedy
-- całej krzywej. punkty = ważne godziny w błędzie; na_granicy = τ przy końcu
-- przedziału (minimum może leżeć poza nim).
create or replace function public.dopasuj_tau_krzywej(
    p_godziny jsonb,
    p_od_h integer,
    p_tau_min float8 default 20,
    p_tau_max float8 default 1000,
    p_dokladnosc float8 default 0.01
)
returns table (
    tau float8,
    t_start float8,
    rmse float8,
    punkty integer,
    na_granicy boolean
)
language plpgsql
immutable
set search_path = public
as $$
declare
    g record;
    v_punkty integer;
    v_wynik record;
    v_zloty constant float8 := (sqrt(5.0) - 1) / 2;
    v_a float8 := p_tau_min;
    v_b float8 := p_tau_max;
    v_c float8;
    v_d float8;
    v_fc float8;
    v_fd float8;
begin
    select * into g from godziny_stygniecia(p_godziny, p_od_h);

    select count(*) into v_punkty
    from unnest(g.wazna, g.t_dom) as w(wazna, t_dom)
    where w.wazna and w.t_dom is not null;

    -- Dwa parametry: potrzeba co najmniej trzech punktów.
    if v_punkty < 3 then
        return;
    end if;

    v_c := v_b - v_zloty * (v_b - v_a);
    v_d := v_a + v_zloty * (v_b - v_a);
    v_fc := (blad_krzywej(g.dlugosc, g.t_dom, g.t_zew, g.wazna, v_c)).rmse;
    v_fd := (blad_krzywej(g.dlugosc, g.t_dom, g.t_zew, g.wazna, v_d)).rmse;
    while v_b - v_a > p_dokladnosc loop
        if v_fc < v_fd then
            v_b := v_d;
            v_d := v_c;
            v_fd := v_fc;
            v_c := v_b - v_zloty * (v_b - v_a);
            v_fc := (blad_krzywej(g.dlugosc, g.t_dom, g.t_zew, g.wazna, v_c)).rmse;
        else
            v_a := v_c;
            v_c := v_d;
            v_fc := v_fd;
            v_d := v_a + v_zloty * (v_b - v_a);
            v_fd := (blad_krzywej(g.dlugosc, g.t_dom, g.t_zew, g.wazna, v_d)).rmse;
        end if;
    end loop;

    tau := (v_a + v_b) / 2;
    select * into v_wynik from blad_krzywej(g.dlugosc, g.t_dom, g.t_zew, g.wazna, tau);
    t_start := v_wynik.t_start;
    rmse := v_wynik.rmse;
    punkty := v_punkty;
    na_granicy := tau - p_tau_min < 1 or p_tau_max - tau < 1;
    return next;
end;
$$;


-- --------------------------------------------------
-- 7. Statystyki okresu stygnięcia do liczenia τ
-- --------------------------------------------------

-- p_ciecia — długości odciętego początku w pełnych godzinach (np. {6,8,12,18,24}).
-- Zwraca jsonb:
--   czujniki, pokrycie_zew   jak w strata_ciepla_h (dla całego zaznaczenia)
--   godziny   [{h, poczatek, dlugosc_h, t_dom, t_zew, wazna}] od p_od − p_przed
--             do p_do; h = numer godziny liczony od p_od (ujemne = przed okresem)
--   warianty  [{n, ...}] dla każdego cięcia n:
--     t_h                      długość okresu po odcięciu [h]
--     t_dom_start, t_dom_koniec  T_dom na granicach (okno ± p_okno)
--     t_zew_sr                 średnia T_zew po odcięciu
--     dt_start, dt_kon, ln_spadku, tau_proste   wersja prosta
--     tau_dokladne, t_start_krzywej, rmse_krzywej, punkty, na_granicy
--                              wersja dokładna: τ i T_start dopasowane do krzywej
--                              (dopasuj_tau_krzywej)
--     r2_krzywej, krzywa       zgodność krzywej z modelu z pomiarem: R² względem
--                              średniej T_dom, krzywa = [[h, T_sym], ...]
--     godziny_wazne, godziny_cieplej  godziny, w których T_zew >= T_dom
--     odch_t_zew               odchylenie standardowe średnich godzinowych T_zew
--                              (ważne godziny po odcięciu)
--     t_dom_pierwsza           zmierzona T_dom w pierwszej ważnej godzinie po odcięciu
create or replace function public.strata_ciepla_tau(
    p_od timestamptz,
    p_do timestamptz,
    p_ciecia integer[] default array[6, 8, 12, 18, 24],
    p_okno interval default interval '90 minutes',
    p_pokrycie_min float8 default 0.9,
    p_przed interval default interval '48 hours',
    p_grupa text default 'mieszkanie',
    p_zew text default 'weather_eprz'
)
returns jsonb
language plpgsql
stable
set search_path = public
as $$
declare
    v_t_s float8 := extract(epoch from p_do - p_od)::float8;
    v_przed_h integer := ceil(extract(epoch from p_przed)::float8 / 3600.0)::integer;
    v_ciecia integer[] := array(select distinct c from unnest(p_ciecia) c where c >= 0 order by c);
    v_czujniki jsonb;
    v_zestaw text[];
    v_pokrycie_zew float8;
    v_godziny jsonb;
    v_warianty jsonb;
begin
    if p_do <= p_od then
        raise exception 'koniec okresu musi być po początku';
    end if;

    select
        coalesce(jsonb_agg(to_jsonb(c) order by c.device_id), '[]'::jsonb),
        array_remove(array_agg(case when c.w_zestawie then c.device_id end order by c.device_id), null)
    into v_czujniki, v_zestaw
    from czujniki_okresu_strat(p_grupa, p_od, p_do, p_pokrycie_min) c;

    select s.pokrycie_s / v_t_s
    into v_pokrycie_zew
    from srednie_w_oknach(array[p_zew], interval '60 minutes', array[p_od], array[p_do]) s;

    -- Godziny liczone od p_od − v_przed_h h, więc są wyrównane do p_od.
    select coalesce(jsonb_agg(jsonb_build_object(
        'h', g.nr - v_przed_h,
        'poczatek', g.poczatek,
        'dlugosc_h', g.dlugosc_h,
        't_dom', g.t_dom,
        't_zew', g.t_zew,
        'wazna', g.wazna
    ) order by g.nr), '[]'::jsonb)
    into v_godziny
    from szereg_godzinowy_strat(
        v_zestaw, p_zew, p_od - make_interval(hours => v_przed_h), p_do
    ) g;

    with
    godz as (
        select *
        from jsonb_to_recordset(v_godziny)
            as x(h integer, dlugosc_h float8, t_dom float8, t_zew float8, wazna boolean)
    ),
    ciecia as (
        select n, p_od + make_interval(hours => n) as od
        from unnest(v_ciecia) as n
        where p_od + make_interval(hours => n) < p_do
    ),
    okna as (
        -- Okno na początku każdego wariantu i jedno wspólne na końcu.
        select
            array_agg(c.od - p_okno order by c.n) || (p_do - p_okno) as poczatki,
            array_agg(c.od + p_okno order by c.n) || (p_do + p_okno) as konce,
            array_agg(c.n order by c.n) as numery
        from ciecia c
    ),
    granice as (
        select o.numery[s.nr] as n, avg(s.srednia) as t_dom
        from okna o
        cross join lateral srednie_w_oknach(
            v_zestaw, interval '15 minutes', o.poczatki, o.konce
        ) s
        group by o.numery[s.nr]
    ),
    zew as (
        select c.n, s.srednia as t_zew_sr
        from ciecia c
        cross join lateral srednie_w_oknach(
            array[p_zew], interval '60 minutes', array[c.od], array[p_do]
        ) s
    ),
    godziny_wariantu as (
        select
            c.n,
            count(*) filter (where g.wazna) as godziny_wazne,
            count(*) filter (where g.wazna and g.t_zew >= g.t_dom) as godziny_cieplej,
            stddev_samp(g.t_zew) filter (where g.wazna) as odch_t_zew,
            (array_agg(g.t_dom order by g.h) filter (where g.wazna))[1] as t_dom_pierwsza
        from ciecia c
        left join godz g on g.h >= c.n
        group by c.n
    ),
    warianty as (
        select
            c.n,
            extract(epoch from p_do - c.od)::float8 / 3600.0 as t_h,
            gs.t_dom as t_dom_start,
            gk.t_dom as t_dom_koniec,
            z.t_zew_sr,
            gs.t_dom - z.t_zew_sr as dt_start,
            gk.t_dom - z.t_zew_sr as dt_kon,
            f.tau as tau_dokladne,
            f.t_start as t_start_krzywej,
            f.rmse as rmse_krzywej,
            f.punkty,
            f.na_granicy,
            gw.godziny_wazne,
            gw.godziny_cieplej,
            gw.odch_t_zew,
            gw.t_dom_pierwsza
        from ciecia c
        left join granice gs on gs.n = c.n
        left join granice gk on gk.n is null
        left join zew z on z.n = c.n
        left join lateral dopasuj_tau_krzywej(v_godziny, c.n) f on true
        left join godziny_wariantu gw on gw.n = c.n
    )
    select coalesce(jsonb_agg(jsonb_build_object(
        'n', w.n,
        't_h', w.t_h,
        't_dom_start', w.t_dom_start,
        't_dom_koniec', w.t_dom_koniec,
        't_zew_sr', w.t_zew_sr,
        'dt_start', w.dt_start,
        'dt_kon', w.dt_kon,
        'ln_spadku', case when w.dt_start > 0 and w.dt_kon > 0
                          then ln(w.dt_start / w.dt_kon) end,
        'tau_proste', case when w.dt_start > 0 and w.dt_kon > 0 and w.dt_start > w.dt_kon
                           then w.t_h / ln(w.dt_start / w.dt_kon) end,
        'tau_dokladne', w.tau_dokladne,
        't_start_krzywej', w.t_start_krzywej,
        'rmse_krzywej', w.rmse_krzywej,
        'punkty', w.punkty,
        'na_granicy', w.na_granicy,
        'godziny_wazne', w.godziny_wazne,
        'godziny_cieplej', w.godziny_cieplej,
        'odch_t_zew', w.odch_t_zew,
        't_dom_pierwsza', w.t_dom_pierwsza
    ) order by w.n), '[]'::jsonb)
    into v_warianty
    from warianty w;

    -- Krzywa z modelu dla dopasowanego τ (wynik główny).
    select coalesce(jsonb_agg(
        w.v || jsonb_build_object(
            'r2_krzywej', k.r2,
            'krzywa', k.krzywa
        ) order by (w.v->>'n')::integer), '[]'::jsonb)
    into v_warianty
    from jsonb_array_elements(v_warianty) as w(v)
    left join lateral (
        select
            1 - sum((c.t_dom - c.t_sym) ^ 2) filter (where c.wazna)
              / nullif(
                    var_pop(c.t_dom) filter (where c.wazna)
                  * count(*) filter (where c.wazna), 0
                ) as r2,
            jsonb_agg(jsonb_build_array(c.h, c.t_sym) order by c.h) as krzywa
        from krzywa_stygniecia(
            v_godziny,
            (w.v->>'n')::integer,
            (w.v->>'tau_dokladne')::float8,
            (w.v->>'t_start_krzywej')::float8
        ) c
    ) k on true;

    return jsonb_build_object(
        'czujniki', v_czujniki,
        'pokrycie_zew', v_pokrycie_zew,
        'godziny', v_godziny,
        'warianty', v_warianty
    );
end;
$$;


-- --------------------------------------------------
-- 8. Uprawnienia
-- --------------------------------------------------

-- Aplikacja czyta też gas_calibration, więc używa klucza service_role;
-- anon/authenticated nie dostają tych funkcji.

revoke execute on function public.srednie_w_oknach(
    text[], interval, timestamptz[], timestamptz[]
) from public, anon, authenticated;

revoke execute on function public.srednie_w_krokach(
    text[], interval, timestamptz, timestamptz, interval
) from public, anon, authenticated;

revoke execute on function public.szereg_godzinowy_strat(
    text[], text, timestamptz, timestamptz, interval, interval
) from public, anon, authenticated;

revoke execute on function public.czujniki_okresu_strat(
    text, timestamptz, timestamptz, float8, interval
) from public, anon, authenticated;

revoke execute on function public.symuluj_stygniecie(float8[], float8[], float8, float8)
    from public, anon, authenticated;

revoke execute on function public.blad_krzywej(float8[], float8[], float8[], boolean[], float8)
    from public, anon, authenticated;

revoke execute on function public.godziny_stygniecia(jsonb, integer)
    from public, anon, authenticated;

revoke execute on function public.dopasuj_tau_krzywej(jsonb, integer, float8, float8, float8)
    from public, anon, authenticated;

revoke execute on function public.krzywa_stygniecia(jsonb, integer, float8, float8)
    from public, anon, authenticated;

revoke execute on function public.strata_ciepla_h(
    timestamptz, timestamptz, interval, float8, float8, text, text
) from public, anon, authenticated;

revoke execute on function public.strata_ciepla_tau(
    timestamptz, timestamptz, integer[], interval, float8, interval, text, text
) from public, anon, authenticated;

grant execute on function public.srednie_w_oknach(
    text[], interval, timestamptz[], timestamptz[]
) to service_role;

grant execute on function public.srednie_w_krokach(
    text[], interval, timestamptz, timestamptz, interval
) to service_role;

grant execute on function public.szereg_godzinowy_strat(
    text[], text, timestamptz, timestamptz, interval, interval
) to service_role;

grant execute on function public.czujniki_okresu_strat(
    text, timestamptz, timestamptz, float8, interval
) to service_role;

grant execute on function public.symuluj_stygniecie(float8[], float8[], float8, float8)
    to service_role;

grant execute on function public.blad_krzywej(float8[], float8[], float8[], boolean[], float8)
    to service_role;

grant execute on function public.godziny_stygniecia(jsonb, integer)
    to service_role;

grant execute on function public.dopasuj_tau_krzywej(jsonb, integer, float8, float8, float8)
    to service_role;

grant execute on function public.krzywa_stygniecia(jsonb, integer, float8, float8)
    to service_role;

grant execute on function public.strata_ciepla_h(
    timestamptz, timestamptz, interval, float8, float8, text, text
) to service_role;

grant execute on function public.strata_ciepla_tau(
    timestamptz, timestamptz, integer[], interval, float8, interval, text, text
) to service_role;
