# RA Duty Scheduler

Monthly RA duty scheduling, built for Villanova Residence Life. RAs mark each night of the month Preferred, Available or
Unavailable. Their GRD runs an OR-Tools model that covers every night, splits weekday and weekend duty fairly within the
month and across months, and grants preferred dates where it can. The GRD reviews the draft, adjusts it, and publishes
it to the staff.

## Who it's for

- **RAs** mark their availability each month and see their staff's published calendar.
- **GRDs** set up their staff's roster, share the staff's invite link with their RAs, build the schedule and publish it.
- **The app's admin** invites GRDs and manages accounts.

Accounts come only from invite links; there is no public sign-up. The scheduling rules are in
[docs/product_definition.md](docs/product_definition.md), and the database setup is in [db/README.md](db/README.md).

## Try it

Live app: <https://01a26296-2474-ba73-1385-dae0165d1d83.share.connect.posit.cloud/>

For demo access (a made-up staff with made-up RAs), ask the app's admin.

### Run it on your own computer (local demo mode, no account needed)

Needs Python 3.11 to 3.13 (the live app runs 3.13) and git.

1. Get the code:
   ```
   git clone https://github.com/xMrMoose/VU-duty-scheduling-app-official.git
   cd VU-duty-scheduling-app-official
   ```
2. Make a virtual environment and install the packages:
   ```
   python -m venv .venv
   .venv\Scripts\activate          # Windows
   source .venv/bin/activate       # macOS or Linux
   pip install -r requirements.txt
   ```
3. Start the app, then open http://localhost:8765 in a browser:
   ```
   shiny run app.py --port 8765
   ```
4. On the sign-in page, under "Local demo mode", click **Demo GRD**, **Demo RA (Ana)** or **Demo admin**. No email
   or password is needed. Sign out to switch roles.
   - **Demo RA (Ana):** mark nights Preferred, Available or Unavailable and submit, then see the published calendar.
   - **Demo GRD:** on Build schedule, pick an area, staff and month on the left, click **Run optimization**, then **Publish**. The
     Fairness so far tab holds the starting point (nights each RA served before the month); Team setup holds the
     roster and invite links.
   - **Demo admin:** makes GRD invite links and manages GRD and RA accounts across staffs.

Local demo mode starts on its own when there is no `.env` file with database or Supabase settings, which a fresh
clone never has. Everything is kept in memory with made-up RAs and is lost when the app stops. The one feature that
doesn't work is **Write AI summary**, which needs a Groq key: put `GROQ_API_KEY=...` in a `.env` file in this
folder to turn it on (that key alone keeps demo mode on).

## Layout

```
app.py                  Shiny for Python app: sign-in, GRD views (build schedule, team setup), RA view, Admin tab
accounts/               sign-in (Supabase Auth), invite and reset links, who may see what
stores/                 data layer: Supabase Postgres (postgres.py) or in memory (memory.py), same behavior
db/                     database tables (schema.sql), setup and admin scripts; see db/README.md
ui_helpers.py           calendar and availability-grid HTML, page CSS
scheduler/model.py      CP-SAT model: hard rules, staged fairness priorities, uncovered-night diagnosis
scheduler/ledger.py     independent rule checker, fairness ledger, calendar and GRD-table printouts
scheduler/catalog.py    campus catalog and hall calendar -> nightly coverage (break nights left out)
scheduler/explain.py    Groq LLM note for the GRD, plus the check of its numbers, names and pronouns
data/campus.json        areas, buildings and staffs, with each staff's size and nightly coverage
data/hall_calendar_2026_27.json   Residence Life closings (break duty is scheduled outside the optimizer)
www/                    sign-in and background photos, logo
tests/                  verification tests (python -m pytest -q)
.github/workflows/      keepalive job that stops the free Supabase project from pausing
data/private/           real data, ignored by git
```

## Run

```
shiny run app.py --port 8765            # the app, at http://localhost:8765
python -m pytest -q                      # the tests (pip install pytest first); with DATABASE_URL, the database too
python db/setup.py                       # database setup (needs DATABASE_URL); see db/README.md
```

The Groq note needs `GROQ_API_KEY`: a secret on Connect Cloud, or locally a `.env` file in this folder containing
`GROQ_API_KEY=...` (the file is gitignored and never committed).
