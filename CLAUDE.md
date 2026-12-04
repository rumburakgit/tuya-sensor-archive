# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Archives temperature/humidity readings from Tuya sensors (Tuya Cloud API, EU endpoint `openapi.tuyaeu.com`) into Supabase (PostgreSQL), plus local Flask dashboards. Plain procedural Python 3.12; identifiers, comments, logs and docs are in Polish — keep that convention. Detailed docs (incl. full DB schema) live in `pobieranie/README.md` and `prezentacja/README.md` (Polish).

## Layout

- `pobieranie/` — the data-collection layer (own `.env` and `requirements.txt`). Archiving is run **manually**, normally via `pobieranie/panel.py`.
- `analityka/` — the analytics layer: SQL only (`000_sensor_exclusions.sql`, then `002_heating_periods.sql`, then `001_sensor_aggregates.sql`, then `003_gas_usage.sql`, then `004_heat_loss.sql`, applied manually in the Supabase SQL Editor; idempotent). Averages are computed **in Postgres** into `sensor_aggregates`; Python only calls `rpc("przelicz_srednie")`. Recalculation belongs to the collection side (`pobieranie/przelicz_srednie.py`, auto-run by `pobieranie/panel.py` after each archive run), never to the presentation layer.
- `prezentacja/` — the presentation layer: reads only from Supabase, must never touch Tuya. Own `.env` (only `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`) and `requirements.txt`. `prezentacja/panel.py` starts/stops presentation servers; `app_echarts.py` (port 5002, imports `app_archive` for data) shows the 4 temperature charts in Apache ECharts; `app_gaz.py` (port 5003, service_role key because it writes `gas_calibration`) estimates gas used for heating from radiator work (`praca_grzejnika()`: radiator − kitchen ≥ 0.2 °C = on, area measured from the boiler-off level −0.7 °C, no time limit; data gaps > 1 h are bridged by a straight line only if the radiator worked at both ends and the gap is ≤ 12 h, returned separately as `mostki` and clearly marked in the app — nothing synthetic is written to the DB), fitting multipliers to clean meter measurements (spec: `zuzycie_gazu/SPECYFIKACJA.md`, SQL: `analityka/003_gas_usage.sql`); `app_wykluczenia.py` (port 5004, service_role key, writes `sensor_exclusions`) shows a sensor's raw readings and lets the user enter periods of bad readings to exclude (spec: `wykluczenia/SPECYFIKACJA.md`); `app_strata.py` (port 5005, service_role key via `app_gaz` because it reads `gas_calibration`; read-only) lets the user brush-select a period on the temperature chart and computes the heat loss coefficient H (steady period; gas from a meter value or `k · pole` from `app_gaz` model A) or the house time constant τ (cooling period: τ and the start temperature fitted to a simulated hourly cooling curve — start temperature by closed-form least squares, τ by golden-section search over 20–1000 h — for cuts N = 6/8/12/18/24 h; main N = smallest one whose τ is within 5% of both the next and the largest-N variant; R² of that curve is the quality check); temperature statistics come from `strata_ciepla_h()`/`strata_ciepla_tau()` in `analityka/004_heat_loss.sql` (nothing stored), thresholds/conditions are checked in Python (spec: `strata_ciepla/SPECYFIKACJA.md`); `streamlit_app.py` shows the same charts for Streamlit Community Cloud (shares `STYL_WYKRESOW`/`WYKRESY_HTML`/`WYKRESY_JS`/`dane_wykresow()` from `app_echarts.py`; reads with the `anon` key, see `odczyt_anon.sql` — `app_archive.py` prefers `SUPABASE_ANON_KEY` over `SUPABASE_SERVICE_ROLE_KEY`); more (Grafana) will be added to its `PREZENTACJE` list.
- `pakiet/` — packaging: `start.py` (launcher window + entry point) and `build.sh` build one PyInstaller `--onefile` executable `dist/czujniki-tuya` containing both panels; `.github/workflows/build.yml` builds it on `ubuntu-22.04` on every relevant push to `main` and replaces the `najnowsza` release. Details in `pakiet/README.md`.
- `.venv/` stays at the repo root.

## Commands

There is no test suite, linter or build step. Run from the repo root:

```bash
./.venv/bin/pip install -r pobieranie/requirements.txt
./.venv/bin/python3 pobieranie/panel.py           # tkinter GUI: buttons for archive.py / archive_metar.py + live console
./.venv/bin/python3 pobieranie/archive.py         # one archive run: Tuya -> Supabase
./.venv/bin/python3 pobieranie/archive_metar.py   # one archive run: METAR EPRZ -> Supabase (--dry-run = no writes)
./.venv/bin/python3 pobieranie/przelicz_srednie.py  # recompute sensor_aggregates (all history; --nowe-od ISO = only since rows inserted after ISO)
./.venv/bin/python3 prezentacja/panel.py          # tkinter GUI: start/stop presentation servers + live log console
./.venv/bin/python3 prezentacja/app_archive.py    # dashboard from Supabase, last 48h, http://127.0.0.1:5001
./.venv/bin/python3 prezentacja/app_echarts.py    # 4 temperature charts in Apache ECharts, http://127.0.0.1:5002
./.venv/bin/python3 prezentacja/app_gaz.py        # gas usage estimate from heating periods, http://127.0.0.1:5003
./.venv/bin/python3 prezentacja/app_wykluczenia.py  # exclude periods of bad sensor readings, http://127.0.0.1:5004
./.venv/bin/python3 prezentacja/app_strata.py     # heat loss coefficient H and time constant τ, http://127.0.0.1:5005
./.venv/bin/python3 -m streamlit run prezentacja/streamlit_app.py  # same charts in Streamlit
./.venv/bin/python3 pobieranie/app.py             # live dashboard straight from Tuya, last 1h, http://127.0.0.1:5000
./.venv/bin/python3 pobieranie/rzeszow_metar_to_csv.py  # standalone METAR (EPRZ) -> CSV in the cwd
./.venv/bin/python3 pakiet/start.py               # launcher window for both panels (entry point of the executable)
./pakiet/build.sh                                 # build dist/czujniki-tuya (own venv pakiet/.venv-build)
```

Scripts need the `.env` of their own directory (`pobieranie/.env`, `prezentacja/.env`; see the READMEs there); they locate it relative to their own file, not the cwd. `.github/workflows/archive.yml` runs `archive.py` (in `pobieranie/`) with GitHub Secrets; it is **`workflow_dispatch` only** — the cron was removed, so README/GEMINI.md statements about "every 15 minutes" are out of date.

## Architecture

- `czujniki.py` — Tuya client layer. Reads credentials from env **at import time** (so callers must `load_dotenv()` before `import czujniki`, as `archive.py` does). Handles HMAC-SHA256 request signing (`podpis`), token fetch/refresh, and `tuya_get()` which retries once on token error codes 1010/1011/1012. Token state is module-level globals (`ACCESS_TOKEN`, `REFRESH_TOKEN`, `TOKEN_EXPIRES_AT`); refreshed tokens are also written back into `.env` via `set_key`.
- `archive.py` — the archiver. For each device in `czujniki.DEVICES`: reads `device:<id>` from `sensor_archive_state`, fetches `/v2.0/cloud/thing/{id}/logs` from `last_success_end_time_ms - 30 min` (or 7 days back on first run), paginates via `has_next`/`next_row_key` → `start_row_key`, upserts into `sensor_readings` on PK `(device_id, event_time_ms, code)`, and only then advances the device state. One device failing doesn't stop others, but the script raises at the end so CI fails.
- Token persistence across CI runs: `archive.py` loads the refresh token from the `tuya_tokens` row in `sensor_archive_state` (overriding `.env`), forces a refresh, and saves the current refresh token back after every page and in `finally`. `app.py` uses only `.env` tokens, so the `.env` and DB copies can diverge.
- `app.py` / `app_archive.py` — single-file Flask apps with the HTML/CSS/Chart.js (CDN) template inline in an `HTML` string. `app.py` calls Tuya live via `czujniki`; `app_archive.py` reads only Supabase (paged in 1000-row chunks) and never touches Tuya.
- `archive_metar.py` — like `archive.py` but for METAR from aviationweather.gov (station EPRZ, `device_id="weather_eprz"`, state key `device:weather_eprz`, 2 h overlap, 24 h windows walked backwards).
- `pobieranie/panel.py` — tkinter GUI; runs the two archivers as subprocesses (`sys.executable -u`, cwd `pobieranie/`) one at a time and streams their output via a reader thread + queue polled with `after()`.
- `prezentacja/panel.py` — same subprocess/queue pattern, but long-running servers: start/stop toggle per entry, waits for the port to open then opens the browser, strips ANSI codes from werkzeug logs.
- Analytics (`analityka/001_sensor_aggregates.sql`): `agreguj_wazona_czasem()` = time-weighted mean where each reading is valid until the next one but at most a max validity (Tuya 15 min, METAR 60 min); buckets aligned to Europe/Warsaw midnight (DST days have 23/25 h); groups sum integrals over all member sensors. `przelicz_srednie(p_od, p_do)` holds the series definitions (`mieszkanie` 3h + each member sensor 3h, `weather_eprz` 1d) and then derived series via `oblicz_roznice()` (`mieszkanie-weather_eprz` 3h = mieszkanie 3h avg minus the Jasionka daily avg of the containing day, metoda `roznica_srednich`, null when the daily avg is missing). New calculations go here as new series in `sensor_aggregates`; the dashboard only plots them (`SREDNIE`/`ROZNICE` lists in `prezentacja/app_archive.py`, matched on seria+okres+metoda). Group membership lives in table `sensor_groups` (`mieszkanie` excludes "Temp Grzejnik"). `przelicz_srednie()` also calls `wykryj_okresy_grzania()` (`002_heating_periods.sql`): heater-on periods = "Temp Grzejnik" rising fast (≥1.5 °C/h over 30 min) and ≥1.0 °C/h faster than "Temp Kuchnias" (sun warms both alike), until the heater sensor stops rising (`rodzaj='wyrazne'`), plus small ones (`rodzaj='drobne'`: a dip-to-peak rise of the heater sensor ≥0.5 °C, reversal threshold 0.2 °C, while the kitchen rises by at most 25% of that rise (`p_drobne_udzial_odn`) and no `wyrazne` period overlaps); results in table `heating_periods`, drawn as orange bands on the dashboard's temperature charts. To verify SQL changes, a local Postgres 16 is available (`/usr/lib/postgresql/16/bin`); compare against an independent Python computation.
- `rzeszow_metar_to_csv.py` — independent of the rest; pulls METAR from aviationweather.gov and writes CSV rows shaped like `sensor_readings` (`device_id="weather_eprz"`) for manual import.
- `api_list` — reference dump of the Tuya Cloud APIs subscribed for this project.

## Gotchas

- **Device lists are duplicated**: `czujniki.DEVICES` (used by `archive.py` and `app.py`) and `app_archive.DEVICES` are separate and currently differ (`app_archive.py` lists more sensors than `czujniki.py` archives). When adding/removing a sensor, update both.
- Tuya reports `va_temperature` in tenths of a degree — divide by 10 (done in both `archive.py` and `czujniki.pobierz_historie`). `va_humidity` is used as-is.
- Timestamps are kept internally in Unix milliseconds (Tuya style) and converted to ISO UTC only when written to `measured_at`.
- **Packaged executable**: panels spawn scripts via `sys.executable -u script.py`; in the frozen build `sys.executable` is the executable itself, so `pakiet/start.py` emulates that interpreter call. The frozen build uses one shared `.env` (next to the exe or `~/.config/tuya-sensor-archive/.env`), loaded into the environment by `start.py`, and passes its path as `SENSOR_ENV_FILE` so `czujniki.py` writes refreshed tokens there. Scripts are bundled as data files, so a new script (or a new library used only by a script) must be added to the lists in `pakiet/build.sh`.
- **Excluded readings**: everything that computes or plots must read `sensor_readings_czyste` (view from `analityka/000_sensor_exclusions.sql` = `sensor_readings` minus active `sensor_exclusions`), never `sensor_readings` directly; only the archivers (write raw data), `przelicz_srednie.py` (looks at `inserted_at`) and `app_wykluczenia.py` (shows raw data) use the table. A trigger on `sensor_exclusions` recomputes aggregates and heating periods for the affected days ± 2 days.
- Scripts use the Supabase `service_role` key, which bypasses RLS — it must never end up in browser-facing code.
