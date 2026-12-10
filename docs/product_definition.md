# Duty Scheduling App: Product Definition

## Problem

Each month, Graduate Resident Directors (GRDs) at Villanova build duty schedules by hand for their Resident Assistant (RA) staff teams,
working from the availability each RA reports. The app collects that availability, then uses an OR-Tools model to produce a draft
schedule that covers every night, splits weekday and weekend duty fairly within the month and across months, and gives RAs their
preferred dates where possible.

## Users

| Role | Can do | Sees |
|---|---|---|
| RA | Mark each date of the month Preferred, Available or Unavailable | Their own submission and the final published calendar. Nothing else. |
| GRD | Set up the team, share the staff's invite link, run the optimizer, edit, lock, publish, override after publishing | Everything for their team: every RA's availability, counts, balances, preferred dates granted |
| Admin (the app's admin, during the pilot) | Load areas, staff teams and buildings; create GRD accounts; upload the academic calendar | Everything |

## Terms

- **Area:** one of Villanova's residential areas: Main Campus, East Campus, West Campus, South Campus, The Commons, or Cabrini Campus.
  An area contains one or more staffs.
- **Staff** (also "staff team"): the group of RAs that is scheduled together. A staff covers one building or several.
  For example, Good Counsel Staff is one of the staffs in the East Campus area.

## Team setup

The GRD picks an **area** and then one or more **staffs**. Each staff is preloaded with its buildings, staff size, and the number of
RAs needed on a weekday night and on a weekend night. The GRD then enters the RAs' names (the roster) and shares the staff's
private invite link (see "Accounts and invite links"). The app never sends email.

Each staff is scheduled separately.

**Scale and time today:** Villanova has roughly 20 GRDs. Building a month's schedule by hand takes a GRD roughly 30–60 minutes,
depending on the GRD. That adds up to about 10–20 GRD-hours per month across campus, or about 80–160 hours over the roughly
8 scheduled months of the year (September to early May). The app replaces the building time; the GRD still reviews and publishes.

## Calendar rules

- A duty date means the **night** of that date.
- **Weekend nights are Friday and Saturday,** plus the night before a weekday with no classes. Those nights get weekend coverage
  and count as weekend duty. For 2026–27 these are Sun Sept 6, the night before Labor Day, and Sun Jan 17, the night before
  Martin Luther King Jr. Day. All other nights are weekdays.
- Duty hours: 8pm–12:30am Sunday through Thursday, and 8pm–2:30am Friday and Saturday. These are for display only; the model
  schedules whole nights.
- **A week runs Sunday to Saturday.**
- Each night's coverage comes from the staff team's weekday or weekend count. The academic calendar can override individual dates,
  for example nights that need extra coverage.
- **Breaks are out of scope for the optimizer.** Break duty (fall, Thanksgiving, winter, spring, Easter, and the week before
  Commencement, May 8–16) is scheduled separately by the GRD and RAs. Break nights have no coverage in the optimizer, don't count toward fairness, and don't affect the back-to-back or
  weekly limits. RAs don't mark availability for them. Break dates come from the Residence Life calendar. Halls close at noon on the
  closing date, which makes that night the first break night. Halls reopen at noon on the reopening date, which makes that night
  regular duty again. For example, fall break duty runs Sat Oct 10 through Sat Oct 17, and regular duty resumes Sun Oct 18.
- When two or more RAs are on duty the same night, their positions are interchangeable. The model only needs a head count per night.

## Hard rules

1. Every night gets its required number of RAs.
2. An RA can only be assigned on a date they marked Preferred or Available.
3. No RA works two nights in a row.
4. No RA works more than 3 nights in a Sunday–Saturday week.

Rules 3 and 4 also apply across month boundaries. Before solving a month, the model loads the previous month's final schedule.

## Scheduling priorities

The optimizer works through these in order. A later priority never gives up an earlier one.

| # | Priority | What it means |
|---|---|---|
| 1 | Coverage | Fill every night. If that's impossible, leave the fewest RA-nights uncovered and explain each gap. |
| 2 | Monthly limit | No RA works more than one night above or below an even split for the month, counted separately for weekday and weekend nights. |
| 3 | Carry-forward | Make cumulative balances as even as possible: weekend first, then weekday. |
| 4 | This month | Among equally fair schedules, pick the most even split for this month. |
| 5 | Preferences | First raise the RA who got the fewest Preferred nights, then maximize the team's total Preferred nights. |
| 6 | Tie-break | Make total balances (weekday plus weekend) as even as possible. |

**In one line: fairness decides how many nights each RA works, and preferences decide which nights.**

## Fairness ledger

- Each RA has two **balances**, one for weekday nights and one for weekend nights:
  balance = nights worked − fair share, summed across months.
- A month's fair share in a category is: nights in that category × RAs per night ÷ RAs on the roster.
- **There are no excused absences.** Unavailable dates never reduce an RA's fair share, so an RA who misses every weekend in one
  month catches up in later months.
- An RA who joins partway through the year starts with a balance of 0.
- The ledger counts the calendar as it stands after the GRD's final edits, including swaps.
- Resetting balances each academic year is out of scope for the pilot.

## Monthly workflow

**RA**

1. Joins once through the staff's invite link, then signs in with their email and password.
2. Marks every date of the month Preferred, Available or Unavailable, then submits. A "mark the rest Available" button speeds this up.
3. Sees the final published calendar.

**GRD**

1. Opens the month with a target submission date and tracks who has submitted. Late submissions are fine.
2. Presses **Run optimization** once every RA has submitted. The GRD can enter availability on behalf of an RA.
3. Reviews the draft calendar alongside a per-RA table. For each RA it shows:
   - weekday and weekend counts for the month
   - cumulative weekday and weekend balances
   - Preferred nights granted ("4 of 6")
   - flags
   - an LLM-written summary
4. Locks assignments to keep, or blocks an RA from a date, and re-runs. Locked assignments stay; the rest is re-optimized.
5. Publishes. After publishing, the GRD can still edit the calendar manually, for example to record a swap between RAs. The app warns
   when an edit breaks a rule but lets the GRD save it.

## When no valid schedule exists

The app still produces the closest draft and labels each uncovered night as one of two kinds:

- **Shortage.** Fewer RAs are available than the night needs. Example: "Oct 31 needs 2; only Ava is available."
- **Rule conflict.** Enough RAs are available, but the rules block them. The model has already confirmed that no schedule can cover
  every night. Example: "Oct 17: Ben and Cara are available but both are on duty Oct 16."

## GenAI component

The LLM receives the solver's output as structured data: counts, balances, preferences not granted, and uncovered nights. It writes a
short plain-English summary for the GRD. Code then checks every name and number in the summary against the solver data and rejects the
summary if any don't match. The LLM never assigns a date.

## Accounts and invite links

Decided 2026-11-16: the GRD shares a private link instead of the app emailing invites, so the app needs no email service.

**Joining a staff**

1. At setup, the GRD enters the staff's roster (RA names) and presses **Create invite link**. The app makes a long random token,
   stores only a hash of it, and shows a link like `https://<app>/?join=<token>`.
2. The GRD shares the link however they like, for example in the staff group chat.
3. The RA opens the link, picks their own name from the roster, and enters an email and a password.
4. The app checks that the link is valid and the name is unclaimed. It then creates the account through the Supabase admin API,
   marked as already confirmed, so Supabase sends no confirmation email. Public sign-up stays turned off, so an invite link is the
   only way to get an account.
5. Later visits: sign in with email and password.

**Controls**

- An invite link expires after 14 days. The GRD can turn it off or replace it at any time.
- Each roster name can be claimed once. The GRD sees who claimed each name (with the email used) and can remove someone, which frees
  the name again.
- **Forgotten password:** the GRD creates a one-time reset link for that RA (valid for 24 hours) and sends it themselves.
- **GRD accounts:** the admin creates a single-use GRD invite link for each GRD, attached to their area and staffs.
- **Risk:** someone outside the staff who gets the link could claim an unclaimed name. Expiry, one claim per name, and the GRD's view
  of who joined limit this. Per-RA single-use links are a fallback if it becomes a problem.

**Permissions:** the Shiny server talks to Supabase with the service-role key, which never reaches the browser. The app code
enforces what each role sees: an RA reads only their own submission and the published calendar.

## Architecture (free services)

| Piece | Service | Notes |
|---|---|---|
| App | Shiny for Python on Posit Connect Cloud | The free plan only deploys from a public GitHub repo. Keys go in Connect Cloud secret variables, and no real RA data goes in the repo. Free plan: up to 5 apps, 4 GB memory, 2 CPUs, 20 active hours a month (not enforced during the beta). |
| Code | Public GitHub repo | Required by the Connect Cloud free plan. Also runs the keep-alive job. |
| Database | Supabase Postgres | Free projects pause after about a week of low activity. A GitHub Actions job queries the database every few days to keep it active. |
| Sign-in | Supabase Auth, email and password | Accounts are created only from invite links. No email is sent, so no email service is needed. |
| AI summary | Groq | Free tier. Key stored as a Connect Cloud secret variable. |

**Why not Cloudflare:** Cloudflare's free services don't fit a Shiny app with OR-Tools. Pages hosts only static files. Python Workers
run short requests (10 ms of CPU each on the free plan) in a WebAssembly Python that can't load OR-Tools' compiled solver, and
Shiny needs a long-running server process. Cloudflare Containers could run the app, but they require the $5/month Workers Paid plan.
A free Cloudflare Tunnel can put an app running on a laptop online, which is useful for a demo but only works while the laptop is on.
