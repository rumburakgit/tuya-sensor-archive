"""
Współczynnik strat ciepła domu H i stała czasowa τ (port 5005).

Wykresy temperatury jak w app_echarts.py; użytkownik zaznacza na wykresie
fragment czasu i wybiera tryb:

  - licz H — okres ustalony (piec grzeje, T_dom stoi):
        H = 1000 · E / (dT_sr · t + τ · ΔT_dom)   [W/K]
    E = (V_gaz − V_cwu) · GAZ_KWH_NA_M3 · η, V_gaz z licznika albo k · pole
    (k — model A z app_gaz.py, dopasowany do czystych pomiarów gas_calibration);
  - licz τ — okres stygnięcia (piec nie grzeje): τ i temperatura startowa
    dopasowane do krzywej stygnięcia (najmniejszy błąd RMS względem pomiaru)
    i wersja prosta z początku i końca, dla odcięcia N = 6/8/12/18/24 h
    początku; N główne = najmniejsze, od którego τ się stabilizuje.

Statystyki temperatur liczy Postgres (analityka/004_heat_loss.sql), gaz
— funkcje app_gaz.py (praca_grzejnika). Aplikacja składa z nich wynik
i sprawdza warunki z progami. Opis: strata_ciepla/SPECYFIKACJA.md.

Czyta gas_calibration, więc używa klucza service_role (z app_gaz.py)
i działa tylko lokalnie (klucz nie trafia do przeglądarki).

Uruchomienie:
    ./.venv/bin/python3 prezentacja/app_strata.py   ->  http://127.0.0.1:5005
"""

import math
import time
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, render_template_string, request

import app_archive
import app_echarts
import app_gaz


app = Flask(__name__)
app.template_filter("liczba")(app_gaz.filtr_liczba)
app.template_filter("czas")(app_gaz.filtr_czas)

supabase = app_gaz.supabase
STREFA = app_gaz.STREFA
KWH_NA_M3 = app_gaz.KWH_NA_M3

NAZWY = {device_id: nazwa for nazwa, device_id in app_archive.DEVICES}

# --------------------------------------------------
# Parametry domyślne i progi (strata_ciepla/SPECYFIKACJA.md)
# --------------------------------------------------

TAU_DOMYSLNE_H = 150.0
ETA_DOMYSLNA = 0.9
V_CWU_DOMYSLNE = 0.0
# Warianty odcięcia początku stygnięcia [h]. N główne wybierane samo:
# najmniejsze N, od którego τ się stabilizuje (wybierz_ciecie()).
CIECIA_H = (6, 8, 12, 18, 24)

# T_dom na granicy okresu: średnia z okna granica ± OKNO_GRANICY_H.
OKNO_GRANICY_H = 1.5
# Czujnik wchodzi do zestawu T_dom, gdy ma ważny odczyt przez ten ułamek okresu.
POKRYCIE_MIN = 0.9
# Tolerancja „pełnych dób” (warunek H 2).
TOLERANCJA_DOB_H = 1.0

H_MIN_T_H = 24
H_MIN_DT = 3.0
H_LEPIEJ_DT = 5.0
H_MAX_DRYF = 0.10
H_MARGINES_ZIMNIEJ = 1.0
H_MIN_UDZIAL_ZIMNIEJ = 0.9
H_MAX_ZMIANA_POGODY = 4.0

TAU_PRZED_H = 48
TAU_MAX_ROZRZUT_PRZED = 1.0
# τ stabilne: zmiana względem kolejnego wariantu N co najwyżej tyle.
TAU_PROG_STABILIZACJI = 0.05
TAU_MAX_ROZNICA_WERSJI = 0.15
# Rozbieżność wersji to ostrzeżenie tylko przy stabilnej T_zew
# (odchylenie standardowe średnich godzinowych T_zew po odcięciu).
TAU_MAX_ODCH_T_ZEW = 2.0
# Dopasowane T_start a zmierzona T_dom w pierwszej godzinie po odcięciu.
TAU_MAX_ROZNICA_STARTU = 0.5
TAU_MIN_T_H = 48
TAU_LEPIEJ_T_H = 72
TAU_MIN_LN = 0.25
TAU_MIN_DT_KON = 3.0
TAU_MIN_R2 = 0.9
# Przedział, w którym dopasuj_tau_krzywej() szuka τ (domyślne wartości funkcji SQL).
TAU_PRZESZUKIWANIE_H = (20, 1000)

# Mnożnik k (model A) liczony z gas_calibration — trzymany chwilę w pamięci.
K_WAZNOSC_S = 300
_k_pamiec = {"czas": 0.0, "wynik": None}

KOMUNIKAT_SQL = "czy wdrożono analityka/004_heat_loss.sql?"


# --------------------------------------------------
# Pomocnicze
# --------------------------------------------------

def warunek(nr, nazwa, wartosc, prog, status, opis=""):
    """status: ok / dopisek / ostrzezenie / blad."""
    return {"nr": nr, "nazwa": nazwa, "wartosc": wartosc, "prog": prog,
            "status": status, "opis": opis}


def liczba(x, miejsca=2):
    return app_gaz.filtr_liczba(x, miejsca)


def procent(x):
    return "—" if x is None else f"{liczba(100 * x, 0)}%"


def interwal(godziny):
    return f"{godziny * 60:.0f} minutes"


def mnoznik_k():
    """Model A z app_gaz.py: (k, liczba pomiarów, błąd „zostaw jeden” w %, pomiary)."""
    if time.time() - _k_pamiec["czas"] > K_WAZNOSC_S or _k_pamiec["wynik"] is None:
        pomiary = app_gaz.pobierz_pomiary()
        modele, _ = app_gaz.ocen_modele(pomiary)
        model_a = next(m for m in modele if m["kod"] == "A")
        _k_pamiec["wynik"] = {
            "k": model_a["wspolczynniki"][0] if model_a["wspolczynniki"] else None,
            "pomiary": sum(1 for p in pomiary if p["aktywny"]),
            "blad_proc": model_a["blad_proc"],
            "lista": pomiary,
        }
        _k_pamiec["czas"] = time.time()
    return _k_pamiec["wynik"]


def warunek_pokrycia(nr, stat):
    """Zestaw czujników T_dom (pokrycie ≥ 90%) i pokrycie T_zew."""
    czujniki = stat["czujniki"]
    w_zestawie = [c for c in czujniki if c["w_zestawie"]]
    poza = [c for c in czujniki if not c["w_zestawie"]]
    pokrycie_zew = stat.get("pokrycie_zew") or 0

    opisy = []
    status = "ok"
    if poza:
        status = "ostrzezenie"
        opisy.append("Poza zestawem T_dom (pokrycie < 90%): " + ", ".join(
            f"{NAZWY.get(c['device_id'], c['device_id'])} ({procent(c['pokrycie'])})"
            for c in poza
        ) + ".")
    if pokrycie_zew < POKRYCIE_MIN:
        status = "ostrzezenie"
        opisy.append(f"T_zew (METAR) pokrywa tylko {procent(pokrycie_zew)} okresu.")
    if len(w_zestawie) * 2 < len(czujniki):
        status = "blad"
        opisy.append("Mniej niż połowa czujników mieszkania ma pokrycie ≥ 90%.")

    return warunek(
        nr, "Pokrycie danymi",
        f"{len(w_zestawie)}/{len(czujniki)} czujników, T_zew {procent(pokrycie_zew)}",
        "każdy czujnik i T_zew ≥ 90% okresu; zestaw ≥ połowa czujników",
        status, " ".join(opisy),
    )


def zaokraglone_doby(od, do):
    """(liczba dób, odchyłka w h) — ta sama godzina lokalna, zmiana czasu wliczona."""
    od_l, do_l = od.astimezone(STREFA), do.astimezone(STREFA)
    doby = round((do_l - od_l).total_seconds() / 86400)
    oczekiwany = (od_l.replace(tzinfo=None) + timedelta(days=doby)).replace(tzinfo=STREFA)
    return doby, abs((do_l - oczekiwany).total_seconds()) / 3600


def praca_i_gaz(od, do):
    """Praca grzejnika z app_gaz.cechy_zakresu(): sumy, ostrzeżenia, mostki.

    Ostrzeżenie o „wzroście mieszkania” dotyczy tylko modelu C z app_gaz.py
    (pole, z którego liczymy, jest liczone dokładnie), więc jest pomijane.
    """
    _, sumy, ostrzezenia, mostki = app_gaz.cechy_zakresu(od, do)
    ostrzezenia = [o for o in ostrzezenia if "wzrost mieszkania" not in o]
    return sumy, ostrzezenia, mostki


def pomiary_w_okresie(od, do):
    """Czyste pomiary gazu (gas_calibration) nachodzące na okres."""
    return [
        p for p in mnoznik_k()["lista"]
        if p["poczatek"] < do and p["koniec"] > od
    ]


def godzina_ms(g):
    """Środek godziny z szeregu godzinowego (ms)."""
    poczatek = datetime.fromisoformat(g["poczatek"])
    return int((poczatek.timestamp() + g["dlugosc_h"] * 1800) * 1000)


# --------------------------------------------------
# Tryb H
# --------------------------------------------------

def licz_h(od, do, tau, eta, v_cwu, v_licznik):
    stat = supabase.rpc("strata_ciepla_h", {
        "p_od": od.isoformat(),
        "p_do": do.isoformat(),
        "p_okno": interwal(OKNO_GRANICY_H),
        "p_pokrycie_min": POKRYCIE_MIN,
        "p_margines": H_MARGINES_ZIMNIEJ,
    }).execute().data

    t_h = stat["t_h"]
    dt_sr = stat["dt_sr"]
    dt_dom = stat["dt_dom"]

    # Gaz: licznik albo szacunek k · pole (szacunek liczony zawsze, dla porównania).
    k = mnoznik_k()
    sumy, ostrzezenia_gazu, mostki = praca_i_gaz(od, do)
    pole = sumy["pole"]
    v_szacunek = k["k"] * pole if k["k"] is not None else None
    if v_licznik is not None:
        v_gaz, zrodlo = v_licznik, "licznik"
    else:
        v_gaz, zrodlo = v_szacunek, "szacunek"

    warunki = []
    dob, odchylka = zaokraglone_doby(od, do)

    warunki.append(warunek(
        1, "Długość okresu", f"{liczba(t_h, 1)} h", f"≥ {H_MIN_T_H} h",
        "ok" if t_h >= H_MIN_T_H else "blad",
    ))
    warunki.append(warunek(
        2, "Pełne doby",
        f"{dob} × 24 h, odchyłka {liczba(odchylka, 1)} h",
        f"start i koniec o tej samej godzinie lokalnej (± {liczba(TOLERANCJA_DOB_H, 0)} h)",
        "ok" if dob >= 1 and odchylka <= TOLERANCJA_DOB_H else "ostrzezenie",
    ))
    if dt_sr is None:
        status_dt, opis_dt = "blad", "Brak danych T_dom albo T_zew."
    elif dt_sr < H_MIN_DT:
        status_dt, opis_dt = "blad", ""
    elif dt_sr < H_LEPIEJ_DT:
        status_dt, opis_dt = "dopisek", f"Lepiej ≥ {liczba(H_LEPIEJ_DT, 0)} K."
    else:
        status_dt, opis_dt = "ok", ""
    warunki.append(warunek(
        3, "Różnica temperatur dT_sr", f"{liczba(dt_sr)} K",
        f"≥ {liczba(H_MIN_DT, 0)} K (lepiej ≥ {liczba(H_LEPIEJ_DT, 0)} K)", status_dt, opis_dt,
    ))

    dryf = None
    if dt_sr and dt_dom is not None and dt_sr > 0:
        dryf = tau * abs(dt_dom) / (dt_sr * t_h)
    warunki.append(warunek(
        4, "Dryf temperatury w domu", f"τ·|ΔT_dom| / (dT_sr·t) = {procent(dryf)}",
        f"≤ {procent(H_MAX_DRYF)}",
        "ok" if dryf is not None and dryf <= H_MAX_DRYF else "ostrzezenie",
        "" if dryf is not None else "Brak danych.",
    ))
    udzial = stat["udzial_zimniej"]
    warunki.append(warunek(
        5, "Na zewnątrz zimniej niż w domu",
        f"T_zew < T_dom − {liczba(H_MARGINES_ZIMNIEJ, 0)} K przez {procent(udzial)} czasu "
        f"({stat['godziny_wazne']}/{stat['godziny']} ważnych godzin)",
        f"≥ {procent(H_MIN_UDZIAL_ZIMNIEJ)} czasu",
        "ok" if udzial is not None and udzial >= H_MIN_UDZIAL_ZIMNIEJ else "ostrzezenie",
    ))
    zmiana = None
    if stat["t_zew_przed"] is not None and stat["t_zew_sr"] is not None:
        zmiana = abs(stat["t_zew_przed"] - stat["t_zew_sr"])
    warunki.append(warunek(
        6, "Stabilna pogoda przed okresem",
        f"|{liczba(stat['t_zew_przed'], 1)} − {liczba(stat['t_zew_sr'], 1)}| = {liczba(zmiana, 1)} K",
        f"≤ {liczba(H_MAX_ZMIANA_POGODY, 0)} K (średnia T_zew z 24 h przed vs z okresu)",
        "ok" if zmiana is not None and zmiana <= H_MAX_ZMIANA_POGODY else "ostrzezenie",
        "" if zmiana is not None else "Brak danych METAR z doby przed okresem.",
    ))
    v_ogrz = None if v_gaz is None else v_gaz - v_cwu
    warunki.append(warunek(
        7, "Gaz na ogrzewanie", f"V_gaz − V_cwu = {liczba(v_ogrz, 3)} m³", "> 0",
        "ok" if v_ogrz is not None and v_ogrz > 0 else "blad",
        "" if v_gaz is not None else "Brak mnożnika k (brak czystych pomiarów gazu) — wpisz V_gaz z licznika.",
    ))
    warunki.append(warunek_pokrycia(8, stat))
    zestaw = sum(1 for c in stat["czujniki"] if c["w_zestawie"])
    if zestaw and min(stat["czujniki_poczatek"], stat["czujniki_koniec"]) < zestaw:
        warunki[-1]["opis"] += (
            " Na granicy okresu nie wszystkie czujniki zestawu mają dane w oknie"
            f" ± {liczba(OKNO_GRANICY_H, 1)} h — ΔT_dom mniej pewne."
        )
        if warunki[-1]["status"] == "ok":
            warunki[-1]["status"] = "ostrzezenie"

    wynik = {"e_kwh": None, "h": None, "h_bez": None}
    if not any(w["status"] == "blad" for w in warunki):
        e_kwh = v_ogrz * KWH_NA_M3 * eta
        mianownik = dt_sr * t_h + tau * (dt_dom or 0)
        wynik["e_kwh"] = e_kwh
        wynik["h_bez"] = 1000 * e_kwh / (dt_sr * t_h)
        if mianownik > 0:
            wynik["h"] = 1000 * e_kwh / mianownik
        else:
            warunki.append(warunek(
                9, "Mianownik z poprawką", f"{liczba(mianownik, 1)} K·h", "> 0", "blad",
                "Dryf temperatury w domu większy niż cała różnica — okres nie był ustalony.",
            ))

    return {
        "tryb": "h",
        "stat": stat,
        "warunki": warunki,
        "wynik": wynik,
        "gaz": {
            "v_gaz": v_gaz, "zrodlo": zrodlo, "v_szacunek": v_szacunek, "pole": pole,
            "pole_mostki": sumy["pole_mostki"], "k": k, "v_cwu": v_cwu,
            "ostrzezenia": ostrzezenia_gazu, "mostki": mostki,
            "pomiary_w_okresie": pomiary_w_okresie(od, do),
        },
        "parametry": {"tau": tau, "eta": eta},
    }


# --------------------------------------------------
# Tryb τ
# --------------------------------------------------

def kandydaci_ciecia(warianty):
    """Warianty odcięcia z τ i co najmniej TAU_MIN_T_H h danych po odcięciu."""
    return [w for w in warianty if w["tau_dokladne"] and w["t_h"] >= TAU_MIN_T_H]


def wybierz_ciecie(warianty):
    """
    N główne: najmniejsze N, od którego τ się stabilizuje — zmiana τ względem
    kolejnego wariantu i względem wariantu z największym N obie
    ≤ TAU_PROG_STABILIZACJI. Brane pod uwagę tylko kandydaci_ciecia(). Bez
    stabilizacji — największe takie N.
    Zwraca (n, stabilne, zmiany [(n, do_kolejnego, do_ostatniego)]).
    """
    kandydaci = kandydaci_ciecia(warianty)
    if not kandydaci:
        return (warianty[0]["n"] if warianty else CIECIA_H[0]), False, []

    ostatni = kandydaci[-1]["tau_dokladne"]
    zmiany = [
        (
            a["n"],
            abs(b["tau_dokladne"] - a["tau_dokladne"]) / a["tau_dokladne"],
            abs(ostatni - a["tau_dokladne"]) / ostatni,
        )
        for a, b in zip(kandydaci, kandydaci[1:])
    ]
    for n, do_kolejnego, do_ostatniego in zmiany:
        if max(do_kolejnego, do_ostatniego) <= TAU_PROG_STABILIZACJI:
            return n, True, zmiany
    return kandydaci[-1]["n"], False, zmiany


def licz_tau(od, do, n_reczne=None):
    """n_reczne = None — N główne wybierane samo (wybierz_ciecie)."""
    ciecia = sorted({*CIECIA_H, *([n_reczne] if n_reczne is not None else [])})
    stat = supabase.rpc("strata_ciepla_tau", {
        "p_od": od.isoformat(),
        "p_do": do.isoformat(),
        "p_ciecia": ciecia,
        "p_okno": interwal(OKNO_GRANICY_H),
        "p_pokrycie_min": POKRYCIE_MIN,
        "p_przed": f"{TAU_PRZED_H} hours",
    }).execute().data

    warianty = {w["n"]: w for w in stat["warianty"]}
    n_stab, stabilne, zmiany = wybierz_ciecie(stat["warianty"])
    n = n_reczne if n_reczne is not None else n_stab
    glowny = warianty.get(n)
    godziny = stat["godziny"]

    sumy, ostrzezenia_gazu, mostki = praca_i_gaz(od, do)
    warunki = []

    grzeje = sumy["czas_pracy_h"] > 0 or mostki
    warunki.append(warunek(
        1, "Piec nie grzeje",
        f"praca grzejnika {liczba(sumy['czas_pracy_h'], 1)} h, pole {liczba(sumy['pole'], 1)} °C·h",
        "praca grzejnika = 0 w całym zaznaczeniu (z odciętym początkiem)",
        "blad" if grzeje else "ok",
        " ".join(ostrzezenia_gazu),
    ))

    # Stała temperatura przed stygnięciem: 48 h, a gdy nie — ostatnie 24 h.
    def rozrzut(od_h):
        t = [g["t_dom"] for g in godziny if od_h <= g["h"] < 0 and g["wazna"]]
        return (max(t) - min(t) if t else None), len(t)

    r48, l48 = rozrzut(-TAU_PRZED_H)
    r24, l24 = rozrzut(-24)
    if l48 < 0.8 * TAU_PRZED_H:
        status2, opis2 = "ostrzezenie", f"Za mało danych przed okresem ({l48}/{TAU_PRZED_H} ważnych godzin)."
    elif r48 <= TAU_MAX_ROZRZUT_PRZED:
        status2, opis2 = "ok", ""
    elif r24 is not None and r24 <= TAU_MAX_ROZRZUT_PRZED:
        status2, opis2 = "dopisek", "Stała temperatura tylko przez ostatnie 24 h — mury mogły nie być równo nagrzane."
    else:
        status2, opis2 = "ostrzezenie", ""
    warunki.append(warunek(
        2, "Dom równo nagrzany przed startem",
        f"rozrzut 48 h: {liczba(r48, 2)} K, 24 h: {liczba(r24, 2)} K",
        f"≤ {liczba(TAU_MAX_ROZRZUT_PRZED, 0)} K przez {TAU_PRZED_H} h (max − min średnich godzinowych)",
        status2, opis2,
    ))

    if stabilne:
        status3 = "ok"
        opis3 = f"τ stabilne od N = {n_stab} h."
    elif not kandydaci_ciecia(stat["warianty"]):
        status3 = "ostrzezenie"
        opis3 = f"Żaden wariant nie ma τ i ≥ {TAU_MIN_T_H} h danych po odcięciu."
    elif not zmiany:
        status3 = "ostrzezenie"
        opis3 = (
            f"Tylko jeden wariant ma ≥ {TAU_MIN_T_H} h danych po odcięciu (N = {n_stab} h) — "
            "stabilizacji nie da się ocenić; zaznacz dłuższe stygnięcie."
        )
    else:
        status3 = "ostrzezenie"
        opis3 = (
            f"Brak stabilizacji — wzięto największe N z ≥ {TAU_MIN_T_H} h danych po odcięciu "
            f"(N = {n_stab} h). Widać dwie stałe czasowe: zaznacz dłuższe stygnięcie."
        )
    if n_reczne is not None:
        opis3 += f" N główne wybrane ręcznie: {n_reczne} h."
    warunki.append(warunek(
        3, "Stabilizacja τ",
        "; ".join(
            f"N={n1}: {liczba(100 * do_kol, 1)}% / {liczba(100 * do_ost, 1)}%"
            for n1, do_kol, do_ost in zmiany
        ) or "za mało wariantów z τ",
        f"zmiana τ względem kolejnego N / względem największego N — obie ≤ "
        f"{procent(TAU_PROG_STABILIZACJI)} (warianty z ≥ {TAU_MIN_T_H} h po odcięciu)",
        status3, opis3,
    ))

    if glowny is None:
        warunki.append(warunek(
            4, "Długość okresu (po odcięciu)", "—", f"≥ {TAU_MIN_T_H} h", "blad",
            f"Zaznaczenie nie jest dłuższe niż odcięte {n} h.",
        ))
    else:
        t_h = glowny["t_h"]
        warunki.append(warunek(
            4, "Długość okresu (po odcięciu)", f"{liczba(t_h, 1)} h",
            f"≥ {TAU_MIN_T_H} h (lepiej ≥ {TAU_LEPIEJ_T_H} h)",
            "blad" if t_h < TAU_MIN_T_H else ("dopisek" if t_h < TAU_LEPIEJ_T_H else "ok"),
            f"Lepiej ≥ {TAU_LEPIEJ_T_H} h." if TAU_MIN_T_H <= t_h < TAU_LEPIEJ_T_H else "",
        ))
        ln = glowny["ln_spadku"]
        warunki.append(warunek(
            5, "Wystarczający spadek",
            f"ln({liczba(glowny['dt_start'], 2)} / {liczba(glowny['dt_kon'], 2)}) = {liczba(ln, 3)}",
            f"≥ {liczba(TAU_MIN_LN, 2)}",
            "ok" if ln is not None and ln >= TAU_MIN_LN else "blad",
        ))
        dt_kon = glowny["dt_kon"]
        warunki.append(warunek(
            6, "Różnica temperatur na końcu", f"{liczba(dt_kon, 2)} K",
            f"≥ {liczba(TAU_MIN_DT_KON, 0)} K",
            "ok" if dt_kon is not None and dt_kon >= TAU_MIN_DT_KON else "blad",
        ))
        cieplej = glowny["godziny_cieplej"]
        warunki.append(warunek(
            7, "Na zewnątrz zimniej niż w domu",
            f"T_zew ≥ T_dom w {cieplej} z {glowny['godziny_wazne']} ważnych godzin",
            "T_zew < T_dom w każdej średniej godzinowej",
            "ok" if not cieplej else "ostrzezenie",
        ))
        r2k = glowny["r2_krzywej"]
        warunki.append(warunek(
            8, "Kontrola jakości (krzywa z modelu)",
            f"R² = {liczba(r2k, 3)}, błąd RMS {liczba(glowny['rmse_krzywej'], 2)} K",
            f"R² ≥ {liczba(TAU_MIN_R2, 1)}",
            "ok" if r2k is not None and r2k >= TAU_MIN_R2 else "ostrzezenie",
            "Krzywa T_dom z modelu jednej stałej czasowej odbiega od pomiaru." if r2k is not None and r2k < TAU_MIN_R2 else "",
        ))

    warunki.append(warunek_pokrycia(9, stat))

    if glowny:
        tp, td = glowny["tau_proste"], glowny["tau_dokladne"]
        if tp and td:
            roznica_wersji = abs(tp - td) / td
            if roznica_wersji > TAU_MAX_ROZNICA_WERSJI:
                # Wersja prosta zakłada stałą T_zew — rozbieżność coś znaczy
                # tylko przy stabilnej T_zew.
                odch = glowny["odch_t_zew"]
                stabilna = odch is not None and odch <= TAU_MAX_ODCH_T_ZEW
                warunki.append(warunek(
                    10, "Zgodność wersji prostej i dokładnej",
                    f"{procent(roznica_wersji)} (odch. std. T_zew {liczba(odch, 1)} K)",
                    f"≤ {procent(TAU_MAX_ROZNICA_WERSJI)}, gdy odch. std. średnich godzinowych "
                    f"T_zew ≤ {liczba(TAU_MAX_ODCH_T_ZEW, 0)} K",
                    "ostrzezenie" if stabilna else "dopisek",
                    "" if stabilna else "Wersja prosta niewiarygodna przy zmiennej T_zew.",
                ))
        if td and glowny["t_start_krzywej"] is not None and glowny["t_dom_pierwsza"] is not None:
            roznica_startu = glowny["t_start_krzywej"] - glowny["t_dom_pierwsza"]
            zgodny = abs(roznica_startu) <= TAU_MAX_ROZNICA_STARTU
            warunki.append(warunek(
                11, "Start krzywej",
                f"T_start {liczba(glowny['t_start_krzywej'], 2)} °C − zmierzona "
                f"{liczba(glowny['t_dom_pierwsza'], 2)} °C = {liczba(roznica_startu, 2)} K",
                f"|różnica| ≤ {liczba(TAU_MAX_ROZNICA_STARTU, 1)} K (pierwsza godzina po odcięciu)",
                "ok" if zgodny else "ostrzezenie",
                "" if zgodny else "Krzywa z modelu startuje daleko od pomiaru — na początku "
                "okresu jeszcze trwa szybkie stygnięcie albo odczyt na starcie jest zaburzony.",
            ))
        if not td:
            warunki.append(warunek(
                12, "Dopasowanie krzywej", "—", "τ dopasowane", "blad",
                "Za mało ważnych godzin po odcięciu, żeby dopasować krzywą.",
            ))
        elif glowny["na_granicy"]:
            warunki.append(warunek(
                12, "Dopasowanie krzywej", f"τ = {liczba(td, 0)} h",
                f"wewnątrz przedziału {TAU_PRZESZUKIWANIE_H[0]}–{TAU_PRZESZUKIWANIE_H[1]} h",
                "ostrzezenie",
                "τ na granicy przeszukiwanego przedziału — najlepsze dopasowanie może leżeć poza nim "
                "(np. T_dom prawie nie spada).",
            ))

    return {
        "tryb": "tau",
        "stat": stat,
        "warunki": warunki,
        "glowny": glowny,
        "warianty": [warianty[c] for c in ciecia if c in warianty],
        "n": n,
        "zakres": (
            (min(w["tau_dokladne"] for w in kandydaci_ciecia(stat["warianty"])),
             max(w["tau_dokladne"] for w in kandydaci_ciecia(stat["warianty"])))
            if kandydaci_ciecia(stat["warianty"]) else None
        ),
        "blad": any(w["status"] == "blad" for w in warunki),
        "wykres": wykres_tau(godziny, glowny, od, n),
    }


def wykres_tau(godziny, glowny, od, n):
    """Dane wykresów stygnięcia: T_dom zmierzona i z modelu, T_zew, ln(T_dom − T_zew)."""
    po_h = {g["h"]: g for g in godziny}
    dane = {
        "t_dom": [[godzina_ms(g), g["t_dom"] if g["wazna"] else None] for g in godziny],
        "t_zew": [[godzina_ms(g), g["t_zew"]] for g in godziny],
        "krzywa": [],
        "ln": [],
        "ln_odciete": [],
        "prosta": [],
        "start_ms": int(od.timestamp() * 1000),
        "ciecie_ms": int((od + timedelta(hours=n)).timestamp() * 1000),
    }
    if glowny and glowny.get("krzywa"):
        dane["krzywa"] = [[godzina_ms(po_h[h]), t] for h, t in glowny["krzywa"] if h in po_h]

    # ln(T_dom − T_zew); prosta o nachyleniu −1/τ dopasowana wyrazem wolnym.
    punkty = []
    for g in godziny:
        if g["h"] < 0 or not g["wazna"] or g["t_dom"] - g["t_zew"] <= 0:
            continue
        ln = math.log(g["t_dom"] - g["t_zew"])
        if g["h"] < n:
            dane["ln_odciete"].append([godzina_ms(g), ln])
        else:
            dane["ln"].append([godzina_ms(g), ln])
            punkty.append((godzina_ms(g), ln))
    tau = glowny["tau_dokladne"] if glowny else None
    if tau and punkty:
        t0 = punkty[0][0]
        b = sum(ln + (ms - t0) / 3.6e6 / tau for ms, ln in punkty) / len(punkty)
        dane["prosta"] = [[ms, b - (ms - t0) / 3.6e6 / tau] for ms in (punkty[0][0], punkty[-1][0])]
    return dane


# --------------------------------------------------
# Strony
# --------------------------------------------------

WYNIK_HTML = """
{% macro tabela_warunkow(warunki) %}
<table class="warunki">
  <tr><th>#</th><th>Warunek</th><th>Wartość</th><th>Próg</th><th>Status</th></tr>
  {% for w in warunki %}
  <tr class="{{ w.status }}">
    <td>{{ w.nr }}</td>
    <td>{{ w.nazwa }}{% if w.opis %}<div class="opis">{{ w.opis }}</div>{% endif %}</td>
    <td>{{ w.wartosc }}</td>
    <td class="slaby">{{ w.prog }}</td>
    <td><span class="status {{ w.status }}">{{ statusy[w.status] }}</span></td>
  </tr>
  {% endfor %}
</table>
{% endmacro %}

{% if r.tryb == 'h' %}
  {% set s = r.stat %}{% set g = r.gaz %}
  {% if r.wynik.h is not none %}
    <div class="wynik">H = {{ r.wynik.h | liczba(1) }} W/K
      <small>bez poprawki na mury: {{ r.wynik.h_bez | liczba(1) }} W/K</small></div>
  {% elif r.wynik.h_bez is not none %}
    <div class="wynik zly">H z poprawką nie do policzenia
      <small>bez poprawki: {{ r.wynik.h_bez | liczba(1) }} W/K</small></div>
  {% else %}
    <div class="wynik zly">Nie liczymy H <small>— okres nie spełnia warunków oznaczonych jako błąd</small></div>
  {% endif %}

  <div class="kom info">Pusty dom: V_cwu = {{ g.v_cwu | liczba(3) }} m³.
    {% if g.zrodlo == 'licznik' %}Gaz z <b>licznika</b>.{% else %}Gaz <b>szacowany</b> jako k · pole — H dziedziczy błąd mnożnika k.{% endif %}
  </div>
  {% for p in g.pomiary_w_okresie %}
    <div class="kom info">Okres nachodzi na czysty pomiar licznika {{ p.poczatek | czas }} – {{ p.koniec | czas }}
      ({{ p.zuzycie | liczba(3) }} m³{% if not p.aktywny %}, nieaktywny{% endif %}).</div>
  {% endfor %}
  {% for m in g.mostki %}<div class="kom mostek"><b>⚠ Linia prosta:</b> {{ m.tekst }}</div>{% endfor %}
  {% for o in g.ostrzezenia %}<div class="kom uwaga">{{ o }}</div>{% endfor %}

  <h3>Składniki</h3>
  <table class="skladniki">
    <tr><td>t</td><td class="l">{{ s.t_h | liczba(1) }} h</td><td class="slaby">długość okresu</td></tr>
    <tr><td>T_dom średnio</td><td class="l">{{ s.t_dom_sr | liczba(2) }} °C</td><td class="slaby">zestaw czujników mieszkania z pokryciem ≥ 90%</td></tr>
    <tr><td>T_zew średnio</td><td class="l">{{ s.t_zew_sr | liczba(2) }} °C</td><td class="slaby">METAR Jasionka</td></tr>
    <tr><td>dT_sr</td><td class="l">{{ s.dt_sr | liczba(2) }} K</td><td class="slaby">T_dom − T_zew</td></tr>
    <tr><td>ΔT_dom</td><td class="l">{{ s.dt_dom | liczba(2) }} K</td><td class="slaby">{{ s.t_dom_koniec | liczba(2) }} − {{ s.t_dom_poczatek | liczba(2) }} °C (okna ± {{ okno_h | liczba(1) }} h na granicach)</td></tr>
    <tr><td>τ</td><td class="l">{{ r.parametry.tau | liczba(0) }} h</td><td class="slaby">parametr</td></tr>
    <tr><td>V_gaz</td><td class="l">{{ g.v_gaz | liczba(3) }} m³</td><td class="slaby">{{ g.zrodlo }}{% if g.zrodlo == 'licznik' and g.v_szacunek is not none %} (szacunek k · pole: {{ g.v_szacunek | liczba(3) }} m³){% endif %}</td></tr>
    <tr><td>pole · k</td><td class="l">{{ g.pole | liczba(1) }} °C·h</td><td class="slaby">
      {% if g.k.k is not none %}k = {{ g.k.k | liczba(4) }} m³/°C·h z {{ g.k.pomiary }} czystych pomiarów{% if g.k.blad_proc is not none %}, błąd „zostaw jeden” {{ g.k.blad_proc | liczba(0) }}%{% endif %}{% else %}brak k{% endif %}
      {% if g.pole_mostki > 0 %} · w tym {{ g.pole_mostki | liczba(1) }} °C·h z linii prostej{% endif %}</td></tr>
    <tr><td>V_cwu</td><td class="l">{{ g.v_cwu | liczba(3) }} m³</td><td class="slaby">pusty dom</td></tr>
    <tr><td>η</td><td class="l">{{ r.parametry.eta | liczba(2) }}</td><td class="slaby">sprawność kotła</td></tr>
    <tr><td>E</td><td class="l">{{ r.wynik.e_kwh | liczba(1) }} kWh</td><td class="slaby">(V_gaz − V_cwu) · {{ kwh_na_m3 | liczba(1) }} kWh/m³ · η</td></tr>
  </table>

  <h3>Warunki</h3>
  {{ tabela_warunkow(r.warunki) }}

{% else %}
  {% set gl = r.glowny %}
  {% if gl and not r.blad %}
    <div class="wynik">τ = {{ gl.tau_dokladne | liczba(0) }} h{% if r.zakres %},
      <span class="zakres">zakres {{ r.zakres[0] | liczba(0) }}–{{ r.zakres[1] | liczba(0) }} h</span>{% endif %}
      <small>wersja prosta: {{ gl.tau_proste | liczba(0) }} h · odcięte {{ r.n }} h
      · T_start z dopasowania {{ gl.t_start_krzywej | liczba(2) }} °C</small></div>
  {% else %}
    <div class="wynik zly">Nie liczymy τ <small>— okres nie spełnia warunków oznaczonych jako błąd
      {% if gl and gl.tau_dokladne %}(dopasowanie dałoby {{ gl.tau_dokladne | liczba(0) }} h){% endif %}</small></div>
  {% endif %}
  <div class="kom info">Do trybu H τ nie przechodzi samo — w trybie H pole τ ma domyślnie {{ tau_domyslne | liczba(0) }} h.</div>

  <h3>Warianty odcięcia początku</h3>
  <table class="skladniki">
    <tr><th>N</th><th class="l">t</th><th class="l">τ dokładne</th><th class="l">T_start</th><th class="l">RMS krzywej</th><th class="l">R² krzywej</th>
        <th class="l">τ proste</th><th class="l">dT_start</th><th class="l">dT_kon</th><th class="l">T_zew śr.</th></tr>
    {% for w in r.warianty %}
    <tr{% if w.n == r.n %} class="glowny"{% endif %}>
      <td>{{ w.n }} h</td><td class="l">{{ w.t_h | liczba(0) }} h</td>
      <td class="l">{{ w.tau_dokladne | liczba(0) }} h</td><td class="l">{{ w.t_start_krzywej | liczba(2) }} °C</td>
      <td class="l">{{ w.rmse_krzywej | liczba(2) }} K</td>
      <td class="l">{{ w.r2_krzywej | liczba(3) }}</td>
      <td class="l">{{ w.tau_proste | liczba(0) }} h</td><td class="l">{{ w.dt_start | liczba(2) }} K</td>
      <td class="l">{{ w.dt_kon | liczba(2) }} K</td><td class="l">{{ w.t_zew_sr | liczba(2) }} °C</td>
    </tr>
    {% endfor %}
  </table>

  <h3>Warunki</h3>
  {{ tabela_warunkow(r.warunki) }}
{% endif %}
"""

HTML = """
<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Strata ciepła — H i τ</title>
<script src="{{ echarts_js }}"></script>
<style>
* { box-sizing: border-box; }
body { font-family: system-ui, sans-serif; max-width: 1200px; margin: auto; padding: 22px;
       background: #f1f5f9; color: #172033; }
h1 { margin-bottom: 4px; }
h3 { margin: 18px 0 8px; }
.sub { color: #64748b; margin-bottom: 18px; line-height: 1.6; }
.controls { margin-bottom: 14px; display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.btn { background: white; border: 1px solid #cbd5e1; padding: 7px 14px; border-radius: 8px;
       cursor: pointer; font-size: 14px; font-weight: 500; }
.btn:hover { background: #f8fafc; border-color: #94a3b8; }
.btn.active, .btn.glowny { background: #2563eb; color: white; border-color: #2563eb; }
.pole { display: flex; align-items: center; gap: 6px; background: white; padding: 4px 10px;
        border-radius: 8px; border: 1px solid #cbd5e1; font-size: 14px; }
.pole select { border: none; font: inherit; font-size: 14px; background: none; color: #1e293b; }
.pole input { border: none; font: inherit; font-size: 14px; outline: none; color: #1e293b; }
.pole input[type=number] { width: 80px; }
.etykieta { font-weight: 600; font-size: 14px; }
.karta { background: white; border-radius: 16px; padding: 20px; box-shadow: 0 3px 12px #0000000a;
         margin-bottom: 18px; overflow-x: auto; }
.tryb-h, .tryb-tau { display: contents; }
body.tau .tryb-h, body.h .tryb-tau { display: none; }
.wynik { font-size: 32px; font-weight: 700; margin: 4px 0 10px; }
.wynik .zakres { font-size: 20px; font-weight: 500; color: #475569; }
.wynik small { font-size: 15px; font-weight: 500; color: #64748b; margin-left: 8px; }
.wynik.zly { color: #991b1b; font-size: 22px; }
.kom { padding: 8px 12px; border-radius: 8px; margin: 6px 0; font-size: 14px; }
.kom.info { background: #e0f2fe; color: #075985; }
.kom.uwaga { background: #fef3c7; color: #92400e; }
.kom.blad { background: #fee2e2; color: #991b1b; }
.kom.mostek { background: repeating-linear-gradient(135deg, #fef3c7 0 10px, transparent 10px 20px);
              border: 2px dashed #92400e; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { padding: 6px 8px; border-bottom: 1px solid #e2e8f0; text-align: left; vertical-align: top; }
th { color: #64748b; font-weight: 600; font-size: 13px; }
td.l, th.l { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
tr.glowny td { font-weight: 600; background: #eff6ff; }
.slaby { color: #64748b; font-size: 13px; }
.opis { color: #64748b; font-size: 13px; margin-top: 2px; }
.status { font-size: 12px; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
.status.ok { background: #dcfce7; color: #166534; }
.status.dopisek { background: #e0f2fe; color: #075985; }
.status.ostrzezenie { background: #fef3c7; color: #92400e; }
.status.blad { background: #fee2e2; color: #991b1b; }
.male-wykresy { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
.male-wykresy > div { height: 320px; }
@media (max-width: 800px) { .male-wykresy { grid-template-columns: 1fr; } }
{{ styl_wykresow | safe }}
</style>
</head>

<body class="h">
<h1>🏠 Strata ciepła domu — H i τ</h1>
<div class="sub">
  Zaznacz myszą fragment czasu na wykresie temperatury (narzędzie zaznaczania jest włączone; kółko myszy przybliża).
  Zaznaczenie przyciąga się do pełnych godzin; od–do można też poprawić ręcznie.
  Statystyki: analityka/004_heat_loss.sql · opis: strata_ciepla/SPECYFIKACJA.md
</div>

<div class="karta">
  <div class="controls">
    <span class="etykieta">Tryb:</span>
    <button class="btn active" id="trybH" onclick="ustawTryb('h')">licz H (okres ustalony)</button>
    <button class="btn" id="trybTau" onclick="ustawTryb('tau')">licz τ (stygnięcie)</button>
  </div>
  <div class="controls">
    <span class="etykieta">Zaznaczenie:</span>
    <label class="pole">od <input type="datetime-local" id="zazOd" step="3600" onchange="przelicz()"></label>
    <label class="pole">do <input type="datetime-local" id="zazDo" step="3600" onchange="przelicz()"></label>
    <span class="tryb-h">
      <label class="pole">τ [h] <input type="number" id="tau" value="{{ tau }}" min="1" step="1" onchange="przelicz()"></label>
      <label class="pole">η <input type="number" id="eta" value="{{ eta }}" min="0.1" max="1.2" step="0.01" onchange="przelicz()"></label>
      <label class="pole">V_cwu [m³] <input type="number" id="vCwu" value="{{ v_cwu }}" min="0" step="0.01" onchange="przelicz()"></label>
      <label class="pole">V_gaz z licznika [m³] <input type="number" id="vLicznik" placeholder="szacunek k · pole" min="0" step="0.001" style="width: 150px" onchange="przelicz()"></label>
    </span>
    <span class="tryb-tau">
      <label class="pole">N główne
        <select id="ciecie" onchange="przelicz()">
          <option value="">auto (stabilizacja τ)</option>
          {% for n in ciecia %}<option value="{{ n }}">{{ n }} h</option>{% endfor %}
        </select></label>
    </span>
    <button class="btn glowny" onclick="przelicz()">Licz</button>
  </div>
  <div id="wynikStatus" class="slaby"></div>
  <div id="wynik"></div>
  <div class="male-wykresy" id="wykresyTau" style="display: none">
    <div id="stygniecieChart"></div>
    <div id="lnChart"></div>
  </div>
</div>

<div class="controls">
  <span class="etykieta">Widok od:</span>
  <label class="pole"><input type="datetime-local" id="widokOd" onchange="wczytaj()"></label>
  <button class="btn" onclick="ustawWidok(7, this)">7 dni</button>
  <button class="btn active" onclick="ustawWidok(14, this)">14 dni</button>
  <button class="btn" onclick="ustawWidok(30, this)">Miesiąc</button>
  <button class="btn" onclick="przesunWidok(-1)">◀</button>
  <button class="btn" onclick="przesunWidok(1)">▶</button>
  <button class="btn" onclick="widokTeraz()">Do teraz</button>
</div>
<div id="loadStatus" class="small" style="margin: -6px 0 12px;"></div>

{{ wykresy_html | safe }}

<script>
{{ wykresy_js | safe }}

const GODZINA_MS = 3600000;
const DOBA_MS = 24 * GODZINA_MS;
let dniWidoku = 14;
let tryb = 'h';
let zaznaczenie = null;   // {od, do, ciecie} w ms
let nrZapytania = 0;
let nrWyniku = 0;

function naDatetimeLocal(ms) {
  const d = new Date(ms);
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
}

function doPelnejGodziny(ms) {
  return Math.round(ms / GODZINA_MS) * GODZINA_MS;
}

// ---------- Widok (zakres wykresów) ----------

function zakresWidoku() {
  const pole = document.getElementById('widokOd').value;
  if (pole) {
    const od = new Date(pole).getTime();
    return [od, od + dniWidoku * DOBA_MS];
  }
  const teraz = Date.now();
  return [teraz - dniWidoku * DOBA_MS, teraz];
}

async function wczytaj() {
  const [od, doMs] = zakresWidoku();
  const moj = ++nrZapytania;
  const status = document.getElementById('loadStatus');
  status.textContent = 'Wczytywanie…';
  try {
    const odp = await fetch('/api/historia?' + new URLSearchParams({ od, do: doMs }));
    const dane = await odp.json();
    if (!odp.ok) throw new Error(dane.blad || odp.status);
    if (moj !== nrZapytania) return;
    pokazDane(dane, od, doMs);
    rysujZaznaczenie();
    status.textContent = '';
  } catch (exc) {
    if (moj !== nrZapytania) return;
    status.textContent = 'Błąd wczytywania danych: ' + exc.message;
  }
}

function ustawWidok(dni, btn) {
  dniWidoku = dni;
  document.querySelectorAll('.controls .btn').forEach(b => {
    if (b.parentElement === btn.parentElement) b.classList.remove('active');
  });
  btn.classList.add('active');
  wczytaj();
}

function przesunWidok(kierunek) {
  const [od] = zakresWidoku();
  const nowyOd = od + kierunek * dniWidoku * DOBA_MS / 2;
  document.getElementById('widokOd').value =
    nowyOd + dniWidoku * DOBA_MS >= Date.now() - 60000 ? '' : naDatetimeLocal(nowyOd);
  wczytaj();
}

function widokTeraz() {
  document.getElementById('widokOd').value = '';
  wczytaj();
}

// ---------- Zaznaczenie ----------

const wykresTemp = chartInstances['tempChart'];
wykresTemp.setOption({
  toolbox: { right: 10, top: 0, feature: { brush: { type: ['lineX', 'clear'] } } },
  brush: { xAxisIndex: 0, brushMode: 'single', brushLink: 'none',
           brushStyle: { color: 'rgba(37, 99, 235, 0.12)', borderColor: 'rgba(37, 99, 235, 0.8)' } }
});

function wlaczZaznaczanie() {
  wykresTemp.dispatchAction({
    type: 'takeGlobalCursor', key: 'brush',
    brushOption: { brushType: 'lineX', brushMode: 'single' }
  });
}

wykresTemp.on('brushEnd', params => {
  const obszar = (params.areas || [])[0];
  if (!obszar || !obszar.coordRange) return;
  let [od, doMs] = obszar.coordRange;
  od = doPelnejGodziny(od);
  doMs = doPelnejGodziny(doMs);
  // Pędzel zastępuje pas zaznaczenia rysowany na wszystkich wykresach.
  wykresTemp.dispatchAction({ type: 'brush', areas: [] });
  if (doMs <= od) return;
  document.getElementById('zazOd').value = naDatetimeLocal(od);
  document.getElementById('zazDo').value = naDatetimeLocal(doMs);
  przelicz();
});

function zaznaczenieZPol() {
  const od = document.getElementById('zazOd').value;
  const doW = document.getElementById('zazDo').value;
  if (!od || !doW) return null;
  return { od: new Date(od).getTime(), do: new Date(doW).getTime() };
}

// Pas zaznaczenia (niebieski) i odcięty początek stygnięcia (szary) na wszystkich wykresach.
function rysujZaznaczenie() {
  const obszary = [];
  if (zaznaczenie) {
    const poczatek = tryb === 'tau' && zaznaczenie.ciecie
      ? Math.min(zaznaczenie.od + zaznaczenie.ciecie * GODZINA_MS, zaznaczenie.do)
      : zaznaczenie.od;
    if (poczatek > zaznaczenie.od) {
      obszary.push([{ xAxis: zaznaczenie.od, itemStyle: { color: 'rgba(100, 116, 139, 0.22)' } },
                    { xAxis: poczatek }]);
    }
    obszary.push([{ xAxis: poczatek, itemStyle: { color: 'rgba(37, 99, 235, 0.10)' } },
                  { xAxis: zaznaczenie.do }]);
  }
  for (const id of ['tempChart', 'jasionkaChart', 'srednieChart', 'roznicaChart']) {
    chartInstances[id].setOption({
      series: [{
        id: 'zaznaczenie', type: 'line', data: [], silent: true,
        markArea: { silent: true, data: obszary }
      }]
    });
  }
}

function ustawTryb(nowy) {
  tryb = nowy;
  document.body.className = nowy;
  document.getElementById('trybH').classList.toggle('active', nowy === 'h');
  document.getElementById('trybTau').classList.toggle('active', nowy === 'tau');
  przelicz();
}

async function przelicz() {
  zaznaczenie = zaznaczenieZPol();
  const status = document.getElementById('wynikStatus');
  const wynik = document.getElementById('wynik');
  if (!zaznaczenie) {
    status.textContent = 'Zaznacz fragment czasu na wykresie temperatury.';
    return;
  }
  // Odcięty początek (tryb τ) przychodzi z odpowiedzią — N główne wybiera serwer.
  zaznaczenie.ciecie = 0;
  rysujZaznaczenie();
  if (zaznaczenie.do <= zaznaczenie.od) {
    status.textContent = 'Koniec zaznaczenia musi być po początku.';
    return;
  }

  const params = new URLSearchParams({
    tryb,
    od: document.getElementById('zazOd').value,
    do: document.getElementById('zazDo').value,
    tau: document.getElementById('tau').value,
    eta: document.getElementById('eta').value,
    v_cwu: document.getElementById('vCwu').value,
    v_licznik: document.getElementById('vLicznik').value,
    ciecie: document.getElementById('ciecie').value
  });
  const moj = ++nrWyniku;
  status.textContent = 'Liczenie…';
  try {
    const odp = await fetch('/api/wynik?' + params);
    const dane = await odp.json();
    if (moj !== nrWyniku) return;
    if (!odp.ok) throw new Error(dane.blad || odp.status);
    status.textContent = '';
    wynik.innerHTML = dane.html;
    zaznaczenie.ciecie = dane.ciecie || 0;
    rysujZaznaczenie();
    pokazWykresyTau(dane.wykres);
  } catch (exc) {
    if (moj !== nrWyniku) return;
    status.textContent = 'Błąd liczenia: ' + exc.message;
    wynik.innerHTML = '';
    pokazWykresyTau(null);
  }
}

// ---------- Wykresy stygnięcia (tryb τ) ----------

let wykresStygniecia = null;
let wykresLn = null;

function pokazWykresyTau(dane) {
  const kontener = document.getElementById('wykresyTau');
  if (!dane) { kontener.style.display = 'none'; return; }
  kontener.style.display = '';
  if (!wykresStygniecia) {
    wykresStygniecia = echarts.init(document.getElementById('stygniecieChart'));
    wykresLn = echarts.init(document.getElementById('lnChart'));
    window.addEventListener('resize', () => { wykresStygniecia.resize(); wykresLn.resize(); });
  }
  const wspolne = {
    animation: false,
    grid: { left: 50, right: 15, top: 60, bottom: 60 },
    tooltip: { trigger: 'axis', valueFormatter: v => v == null ? '—' : v.toFixed(2) },
    legend: { bottom: 0 },
    xAxis: { type: 'time', axisLabel: { hideOverlap: true } }
  };
  const odciecie = {
    silent: true,
    data: [[{ xAxis: dane.start_ms, itemStyle: { color: 'rgba(100, 116, 139, 0.22)' } }, { xAxis: dane.ciecie_ms }]]
  };
  wykresStygniecia.setOption(Object.assign({}, wspolne, {
    title: { text: 'T_dom zmierzona i z modelu (τ dokładne)', textStyle: { fontSize: 14 } },
    yAxis: { type: 'value', name: '°C', scale: true },
    series: [
      { name: 'T_dom (średnie godzinowe)', type: 'line', showSymbol: false, data: dane.t_dom, markArea: odciecie },
      { name: 'T_dom z modelu', type: 'line', showSymbol: false, data: dane.krzywa, lineStyle: { type: 'dashed', width: 2 } },
      { name: 'T_zew', type: 'line', showSymbol: false, data: dane.t_zew, lineStyle: { width: 1 } }
    ]
  }), { notMerge: true });
  wykresLn.setOption(Object.assign({}, wspolne, {
    title: { text: 'ln(T_dom − T_zew) — przy dobrym modelu prosta o nachyleniu −1/τ', textStyle: { fontSize: 14 } },
    yAxis: { type: 'value', name: 'ln K', scale: true },
    series: [
      { name: 'ln(T_dom − T_zew)', type: 'scatter', symbolSize: 4, data: dane.ln },
      { name: 'odcięty początek', type: 'scatter', symbolSize: 4, itemStyle: { color: '#94a3b8' }, data: dane.ln_odciete },
      { name: 'nachylenie −1/τ', type: 'line', showSymbol: false, data: dane.prosta, lineStyle: { type: 'dashed', width: 2 } }
    ]
  }), { notMerge: true });
}

wlaczZaznaczanie();
wczytaj();
przelicz();
</script>
</body>
</html>
"""


@app.route("/")
def home():
    return render_template_string(
        HTML,
        echarts_js=app_echarts.ECHARTS_JS,
        styl_wykresow=app_echarts.STYL_WYKRESOW,
        wykresy_html=app_echarts.WYKRESY_HTML,
        wykresy_js=app_echarts.WYKRESY_JS,
        tau=f"{TAU_DOMYSLNE_H:g}",
        eta=f"{ETA_DOMYSLNA:g}",
        v_cwu=f"{V_CWU_DOMYSLNE:g}",
        ciecia=CIECIA_H,
    )


@app.route("/api/historia")
def api_historia():
    """Dane czterech wykresów temperatury (jak w app_echarts.py)."""
    try:
        return jsonify(app_echarts.dane_wykresow(
            request.args.get("od", type=int),
            request.args.get("do", type=int),
        ))
    except Exception as exc:
        app.logger.exception("Błąd odczytu archiwum Supabase")
        return jsonify({"blad": str(exc)}), 500


def parametr(nazwa, domyslny=None):
    tekst = (request.args.get(nazwa) or "").strip().replace(",", ".")
    return float(tekst) if tekst else domyslny


@app.route("/api/wynik")
def api_wynik():
    """Wynik H albo τ dla zaznaczenia: HTML wyniku i dane wykresów stygnięcia."""
    try:
        od = app_gaz.z_formularza(request.args["od"])
        do = app_gaz.z_formularza(request.args["do"])
        if do <= od:
            return jsonify({"blad": "koniec zaznaczenia musi być po początku"}), 400

        if request.args.get("tryb") == "tau":
            ciecie = parametr("ciecie")
            if ciecie is not None and ciecie < 0:
                return jsonify({"blad": "N nie może być ujemne"}), 400
            r = licz_tau(od, do, None if ciecie is None else int(ciecie))
        else:
            tau = parametr("tau", TAU_DOMYSLNE_H)
            eta = parametr("eta", ETA_DOMYSLNA)
            if tau <= 0 or eta <= 0:
                return jsonify({"blad": "τ i η muszą być dodatnie"}), 400
            r = licz_h(od, do, tau, eta, parametr("v_cwu", V_CWU_DOMYSLNE), parametr("v_licznik"))

        html = render_template_string(
            WYNIK_HTML,
            r=r,
            statusy={"ok": "OK", "dopisek": "dopisek", "ostrzezenie": "ostrzeżenie", "blad": "błąd"},
            okno_h=OKNO_GRANICY_H,
            kwh_na_m3=KWH_NA_M3,
            tau_domyslne=TAU_DOMYSLNE_H,
        )
        return jsonify({"html": html, "wykres": r.get("wykres"), "ciecie": r.get("n")})

    except ValueError as exc:
        return jsonify({"blad": f"niepoprawna wartość: {exc}"}), 400
    except Exception as exc:
        app.logger.exception("Błąd liczenia strat ciepła")
        return jsonify({"blad": f"{exc} ({KOMUNIKAT_SQL})"}), 500


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5005,
        debug=False,
    )
