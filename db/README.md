# Database (Supabase Postgres)

The app keeps staffs, rosters, availability and published schedules in a free Supabase Postgres database, so data
survives restarts and every app instance sees the same data. Without a database it falls back to an in-memory store
(lost on restart), which the tests also use.

## Connection string

The app reads one secret, `DATABASE_URL`: the **Session pooler** connection string from Supabase (project page →
**Connect** → Session pooler). It looks like
`postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres`.

- **Locally:** one line in the `.env` file in the app folder (gitignored): `DATABASE_URL=...`
- **Connect Cloud:** a secret variable named `DATABASE_URL`.

Never commit it, paste it into chat, or print it. Use the Session pooler, not "Direct connection": the direct one is
IPv6-only on the free plan and doesn't work from Connect Cloud.

## Sign-in keys

Sign-in uses Supabase Auth. The app needs two more values, from Supabase → Project Settings → API Keys:

```
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_SECRET_KEY=sb_secret_...        (or the older service_role key)
```

Put them in `.env` locally and as Connect Cloud secret variables. The secret key can create and delete accounts:
never commit it or paste it anywhere else. In Supabase → Authentication → Sign In / Providers, turn **off** "Allow
new users to sign up", so the invite link is the only way to get an account (the app's admin calls still work).

If `DATABASE_URL` is set but these two aren't, the app refuses to start rather than run without sign-in. With none
of the three, it runs in local demo mode (data in memory, "Demo GRD" and "Demo RA" buttons).

## Set up (once, or after changing schema.sql or data/campus.json)

```
python db/setup.py
```

It creates the `duty` schema and its tables (`db/schema.sql`), loads the staffs from `data/campus.json` (the 15 real
staffs plus Demo Hall Staff, a made-up staff in the made-up Demo Campus area), and publishes September and October
2026 for Demo Hall Staff's made-up RAs. It is safe to run again: it never
deletes or replaces RAs, availability or published months.

## Admin tasks

```
python db/admin.py admin EMAIL                # the admin account, or a new set-password link for it
python db/admin.py demo-accounts              # demo GRD and demo RA (Ana), both on Demo Hall Staff only
python db/admin.py grd-invite [STAFF_ID ...]  # single-use GRD invite link, 14 days (no ids: the GRD picks their staff)
python db/admin.py demo-fill STAFF_ID off     # stop filling missing availability with made-up data
```

**The admin account** is made once with `admin EMAIL --name "First Last"`. Its first password is random and never
shown; the command writes a one-time set-password link (24 hours) to `data/private/admin_link.md`, and the admin opens
it to choose their password. Run it again for a new link if the admin forgets the password. After that, the admin signs
in like anyone else and gets an **Admin** tab: make a GRD invite link (single use, 14 days, shown once), turn off unused
links, see every GRD with their name and staff, move a GRD to another staff, or remove a GRD. A GRD opens the link,
picks their area and then the staff they're in charge of, and creates their account with their name, email and
password; they run that staff. The admin also sees every staff on the GRD tabs.

Demo account passwords (`demo_accounts.md`), GRD invite links and the admin link go only to `data/private/`
(gitignored), never to the repo or the screen; share the demo passwords only privately, for example with Residence
Life. The demo GRD and demo RA reach only Demo Hall Staff, so real staffs like Good Counsel can go live while the demo
stays available. Demo Campus is left out of the area list a GRD picks from when signing up. Before a staff uses real
RA names, check that its demo fill is off.

## Tables

| Table | Holds |
|---|---|
| `staffs` | The staffs from `data/campus.json` (15 real, 1 demo), plus `demo_fill` (fill missing availability with made-up data; on only for Demo Hall Staff) |
| `ras` | Each staff's roster. `user_id` is the sign-in account that claimed the name |
| `months` | A staff's month and its target submission date |
| `availability` | Each RA's P / A / U mark for each night |
| `submissions` | Who submitted, when, and the source: `ra`, `grd` or `demo` |
| `schedules` | A published month: roster, coverage and availability as published, uncovered-night diagnosis |
| `assignments` | The published nights, one row per RA per night |
| `balances` | Each RA's cumulative weekday and weekend balance after each published month (carry-forward) |
| `starting_counts` | Nights each RA worked before a month, entered by the GRD (for a staff that starts mid-year, or a correction); replaces carry-forward for that month |
| `accounts` | Each sign-in account: Supabase Auth user id, email, role (admin, grd, ra). No passwords |
| `grd_staffs` | The staffs each GRD runs |
| `invites` | Invite and reset links: only a SHA-256 hash of each link's token, its expiry, and when it was used or turned off |

## Security

- The tables are in their own `duty` schema, which Supabase's web API doesn't serve. Supabase's browser roles (`anon`,
  `authenticated`) have no access to it, and row-level security is on with no policies as a second lock.
- Only the app's server connects, with `DATABASE_URL`. Nothing in the browser talks to the database.
- Passwords live only in Supabase Auth. Links are 256-bit random tokens; the database keeps only their hash, so a
  link can't be rebuilt from it. Staff links expire after 14 days; GRD and reset links work once.
- Every permission check runs on the server: a GRD only reaches their own staffs, an RA only their own availability.
  Before any save, the app re-checks that the account still exists, so a removed RA is signed out.
- Wrong passwords count for 10 minutes. Sign-in pauses for one visitor on one email after 5, for one email from all
  visitors together after 20, and for one visitor on any email after 50 (high, because campus Wi-Fi may put many
  people behind one address). A stranger's 5 wrong guesses pause only the stranger; pausing the real user takes 20,
  from at least 4 addresses. The visitor's address comes from `X-Forwarded-For`: Fastly, in front of Connect Cloud,
  adds the visitor's address there, and Connect Cloud then adds the Fastly server's, the rightmost public entry
  (`FASTLY_RANGES` in `accounts/service.py`). So the visitor is the entry just left of that one, which a visitor
  can't write. An IPv6 visitor counts by its /64 block. Without an address, all sign-ins count as one visitor for
  the limit of 5 per email, as before.
- The app passes the visitor's address to Supabase in `Sb-Forwarded-For`, so Supabase's own sign-in rate limit, which
  is per address, counts each visitor instead of the whole app. That needs **Enable IP address forwarding** on, in
  the dashboard under Authentication → Rate Limits. Refused sign-ins are logged with the visitor's address, never the
  email.

## Keeping the free project awake

Supabase pauses a free project after about a week without activity. The GitHub Actions job
[`.github/workflows/keepalive.yml`](../.github/workflows/keepalive.yml) runs `python db/keepalive.py` every 3 days: one
read-only query that prints only the number of staffs. It needs the connection string as a repository secret named
`DATABASE_URL` (GitHub: Settings > Secrets and variables > Actions > New repository secret). To run it right away, open
the Actions tab, pick **Keep Supabase awake** and press **Run workflow**. If the project does pause, restore it from the
Supabase dashboard; no data is lost.

## Tests

`python -m pytest -q` runs the store tests in memory, and also against the database when `DATABASE_URL` is set. The
database tests create a throwaway schema (`duty_test_<random>`) and drop it afterwards; they never touch `duty`.
