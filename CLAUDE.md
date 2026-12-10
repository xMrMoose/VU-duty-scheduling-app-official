# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

RA Duty Scheduler: a Shiny for Python app, built for Villanova Residence Life, that makes monthly RA duty schedules
with an OR-Tools CP-SAT model. It runs on Posit Connect Cloud (Python 3.13), with Supabase Postgres for data and
Supabase Auth for sign-in. `docs/product_definition.md` is the rule book for the scheduler, and `db/README.md` covers
the database.

## Commands

Use the project's virtual environment (`.venv\Scripts\python.exe` on Windows), with `pytest` installed on top of
`requirements.txt`. `requirements.txt` pins the versions the deployed app runs, so pytest stays out of it; a global
Python may have newer packages (for example Shiny) that behave differently.

```
shiny run app.py --port 8765 --reload               # the app, at http://localhost:8765
python -m pytest -q                                  # all tests
python -m pytest -q tests/test_store.py::test_staffs_and_demo_roster  # one test (or -k PATTERN)
python db/setup.py                                   # create or upgrade the database (safe to run again)
python db/admin.py --help                            # admin account, demo accounts, GRD invite links, demo fill
```

There is no linter or formatter config.

## The environment decides the mode

Check which database the environment points at before running the app, the tests or any `db/` script.

- `stores.database_url()` reads `DATABASE_URL` from the **environment first**, and loads `.env` only if it isn't set.
  `accounts.supabase_settings()` relies on that same load, so when `DATABASE_URL` is set in the environment,
  `SUPABASE_URL` and `SUPABASE_SECRET_KEY` must be too (the app then refuses to start rather than mix sources).
- `DATABASE_URL` set → `PostgresStore`. Not set → `MemoryStore`, with the demo staff's first months published.
- Supabase keys set → `SupabaseAuth`. A database without the keys → the app refuses to start. Neither → **local demo
  mode**: `FakeAuth`, in-memory data, and Demo GRD / Demo RA / Demo admin buttons on the sign-in page. `GROQ_API_KEY`
  on its own keeps demo mode on.
- With `DATABASE_URL` set, each store test also runs against Postgres, in a throwaway `duty_test_<random>` schema that
  is dropped afterwards. `tests/test_supabase_auth.py` runs only with the Supabase keys, and creates and then deletes a
  real `@example.com` user.

## Architecture

- **`app.py`**: the whole Shiny app. `STORE`, `AUTH` and `ACCOUNTS` are created once at import and shared by every
  session. Module-level functions build the views (`grd_ui`, `ra_ui`, `admin_ui`, the sign-in, join and reset forms).
  One `server()` holds all the reactives. `page()` picks the view from the signed-in `Identity`, or from a `?join=` or
  `?reset=` link. GRD views re-read data every `REFRESH_SECONDS` to pick up what RAs did in their own sessions. The
  optimizer (up to 20 s per stage) and the Groq call run synchronously in the server.
- **Permissions are enforced on the server.** Account, invite and roster actions go through
  `accounts/service.py` (`AccountService`), which checks the caller's role and staffs. Schedule actions get their staff
  from the `team()` reactive, which refuses any staff the GRD doesn't run. `fresh()` re-checks the account before a
  change, so a removed user is signed out. Hiding a button is never the only protection.
- **`stores/`**: `BaseStore` (`base.py`) holds all the data logic: demo rosters and availability, running the
  optimizer, publishing, carry-forward balances, and edits after publishing. `MemoryStore` and `PostgresStore` only
  implement storage (the `_load_*` / `_save_*` methods plus account and invite storage), so they behave the same. A
  new storage method goes in both. The `store` fixture in `tests/test_store.py` runs each test against both (and
  `tests/test_accounts.py` imports that fixture).
- **`scheduler/`**:
  - `model.py`: one staff, one month. Hard rules (Preferred or Available nights only, no back-to-back nights, at most
    3 nights per Sunday–Saturday week, looking back into last month) and six priorities solved in stages. Each stage
    fixes its best value before the next starts, so a later stage never gives up an earlier one. It also handles GRD
    locks and blocks, and diagnoses uncovered nights as a shortage or a rule conflict.
  - `ledger.py`: a rule checker and fairness ledger written separately from the model. The tests check the solver's
    output against it, so keep it independent of `model.py`.
  - `catalog.py`: `data/campus.json` and the hall calendar → nightly coverage. Break nights get no coverage.
  - `explain.py`: the Groq summary for the GRD. `check_note()` rejects a note with any number or name not in the
    solver's facts, then retries once; if that fails too, no note is shown. The LLM never assigns a night.
- **`db/schema.sql`** is idempotent and re-run by `db/setup.py` on every setup. There's no migration tool: a schema
  change is added as `add column if not exists`, `alter ... set default`, or a guarded `do $$ ... $$` block, so
  existing databases pick it up. The tables live in a private `duty` schema with row-level security on and **no
  policies, on purpose**. Only the app's server reaches them, over `DATABASE_URL`, and `setup.py` revokes Supabase's
  `anon` and `authenticated` roles. Don't add RLS policies or expose the schema.

## Calendar and school year

- The app knows one school year: `MONTHS` in `stores/base.py`, and the calendar file `data/hall_calendar_2026_27.json`
  (named in `scheduler/catalog.py`, `load_hall_calendar`).
- Weekend nights are Friday, Saturday and the `extra_weekend_nights` in the calendar file, recalculated from the file
  each time. Changing a date in an already-published month changes those RAs' fairness balances after the fact, so
  only add or change future dates. Published months keep the coverage they were published with.
- Don't change `random_seed` in `scheduler/model.py`: it would change every generated schedule.

## Data and privacy conventions

The repo is public.
- Every RA name in code, tests and demo data is made up (`NAME_POOL` in `stores/base.py`), and test emails use
  `@example.com`. Real rosters, availability and schedules live only in the database or in `data/private/`
  (gitignored). Staff, hall and area names in `data/campus.json` are public on purpose.
- `demo_fill` (made-up RAs and availability) is on only for Demo Hall Staff, the staff marked `"demo": true` in
  `data/campus.json`. `db/setup.py` sets it only when it adds a staff, and never changes it afterwards. `MemoryStore`
  turns it on for every staff on purpose, because local demo mode's Demo GRD runs every staff.
- `db/admin.py` writes links and demo passwords only to `data/private/` and never prints them. Secrets come from the
  environment or `.env` (gitignored), and the code never prints the connection string.

## Style

Modules start with a plain-English docstring that says what they do and why; the app's modules (not the tests) use
`from __future__ import annotations`. Lines are wrapped at about 120 characters.
