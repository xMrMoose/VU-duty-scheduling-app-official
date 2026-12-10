"""Monthly RA duty scheduler built on OR-Tools CP-SAT.

It schedules one staff team for one month. The rules and priorities come from docs/product_definition.md.

Hard rules: only Preferred or Available nights, no back-to-back nights, and at most 3 nights in a
Sunday-Saturday week. The last two rules also look back into last month's final schedule.

The GRD can lock an RA on a night (kept on duty) or block an RA from a night (never on duty), then re-run;
everything else is re-optimized around them. check_locks() explains any lock that breaks a hard rule.

Priorities are solved in order. Each stage fixes its best value before the next stage starts, so a later
stage never gives up an earlier one:
  1. coverage        fewest uncovered RA-nights (0 means every night is filled)
  2. monthly limit   no RA more than 1 night above or below an even split, per category
  3. carry-forward   smallest gap in cumulative balances (weekend, then weekday)
  4. this month      most even monthly split (weekend, then weekday)
  5. preferences     raise the RA with the fewest Preferred nights, then maximize the team total
  6. tie-break       smallest gap in total (weekday + weekend) balances
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from ortools.sat.python import cp_model

PREFERRED, AVAILABLE, UNAVAILABLE = "P", "A", "U"
CATEGORIES = ("weekend", "weekday")
WEEKEND_NIGHTS = (4, 5)      # date.weekday() values for Friday and Saturday
MAX_NIGHTS_PER_WEEK = 3
SCALE = 100                  # the model stores balances in hundredths so it can use integers
BIG = 10_000 * SCALE


def category(d: date, extra_weekend: frozenset[date] | set[date] = frozenset()) -> str:
    """Friday and Saturday nights are weekend nights, plus any night the calendar marks as one
    (for example the Sunday before Labor Day)."""
    return "weekend" if d.weekday() in WEEKEND_NIGHTS or d in extra_weekend else "weekday"


def week_start(d: date) -> date:
    """The Sunday that starts d's Sunday-Saturday week."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


def even_share(dates: list[date], coverage: dict[date, int], n_ras: int, cat: str,
               extra_weekend: frozenset[date] | set[date] = frozenset()) -> float:
    """Each RA's fair share of RA-nights in one category for the month."""
    return sum(coverage[d] for d in dates if category(d, extra_weekend) == cat) / n_ras


def monthly_limit(share: float) -> tuple[int, int]:
    """Allowed range: one night below or above what an even split would give."""
    return max(0, math.floor(share) - 1), math.ceil(share) + 1


@dataclass
class MonthInput:
    ras: list[str]
    dates: list[date]                                   # every date in the month, in order
    availability: dict[tuple[str, date], str]           # (ra, date) -> "P" / "A" / "U"
    coverage: dict[date, int]                           # RAs needed each night
    prior_assignments: dict[date, list[str]] = field(default_factory=dict)      # last month's final schedule
    prior_balance: dict[tuple[str, str], float] = field(default_factory=dict)   # (ra, category) -> balance
    locked: set[tuple[str, date]] = field(default_factory=set)     # GRD: keep this RA on this date
    blocked: set[tuple[str, date]] = field(default_factory=set)    # GRD: never this RA on this date
    extra_weekend: set[date] = field(default_factory=set)          # extra nights that count as weekend nights
    use_history: bool = True       # False: fairness within this month only (used for comparisons)
    use_monthly_limit: bool = True
    time_limit_s: float = 20.0     # per stage
    workers: int = 1               # 1 thread makes tie-breaks repeatable from run to run

    def cat(self, d: date) -> str:
        return category(d, self.extra_weekend)

    def share(self, cat: str) -> float:
        return even_share(self.dates, self.coverage, len(self.ras), cat, self.extra_weekend)


class LockConflict(ValueError):
    """The GRD's locks break a hard rule, so no schedule can keep them all. .problems lists each reason."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def can_work(inp: MonthInput, r: str, d: date) -> bool:
    return inp.availability.get((r, d), UNAVAILABLE) in (PREFERRED, AVAILABLE) and (r, d) not in inp.blocked


def check_locks(inp: MonthInput) -> list[str]:
    """Plain-language reasons the GRD's locks can't all hold. An empty list means solve() will find a schedule
    that keeps every lock: the locks are the only fixed assignments, and the coverage slack lets every other
    RA-night stay empty, so these checks are exactly the ways locks alone can break a hard rule."""
    problems = []
    date_set = set(inp.dates)
    for r, d in sorted(inp.locked & inp.blocked, key=lambda p: (p[1], p[0])):
        problems.append(f"{r} is both locked and blocked on {d:%a %b %d}")
    for r, d in sorted(inp.locked, key=lambda p: (p[1], p[0])):
        if r not in inp.ras:
            problems.append(f"{r} is locked on {d:%a %b %d} but is not on the roster")
        elif d not in date_set:
            problems.append(f"{r} is locked on {d:%a %b %d}, which is not in this month")
        elif inp.coverage[d] == 0:
            problems.append(f"{r} is locked on {d:%a %b %d}, a break night")
        elif inp.availability.get((r, d), UNAVAILABLE) not in (PREFERRED, AVAILABLE):
            problems.append(f"{r} is locked on {d:%a %b %d} but marked Unavailable that night")
    locked = {(r, d) for r, d in inp.locked if r in inp.ras and d in date_set}
    for d in inp.dates:
        n = sum(1 for _, ld in locked if ld == d)
        if n > inp.coverage[d]:
            problems.append(f"{n} RAs locked on {d:%a %b %d}, which needs only {inp.coverage[d]}")
    before = prior_nights(inp)
    for r in inp.ras:
        mine = {d for rr, d in locked if rr == r}
        for d in sorted(mine):
            if d + timedelta(days=1) in mine:
                problems.append(f"{r} is locked on back-to-back nights {d:%b %d} and {d + timedelta(days=1):%b %d}")
        if inp.dates and inp.dates[0] in mine and inp.dates[0] - timedelta(days=1) in before[r]:
            problems.append(f"{r} is locked on {inp.dates[0]:%b %d} but worked the night before (last month)")
        for ws in sorted({week_start(d) for d in mine}):
            n = sum(1 for d in mine if week_start(d) == ws) + sum(1 for p in before[r] if week_start(p) == ws)
            if n > MAX_NIGHTS_PER_WEEK:
                problems.append(f"{r} is locked on {n} nights the week of {ws:%b %d} (max {MAX_NIGHTS_PER_WEEK})")
    return problems


def prior_nights(inp: MonthInput) -> dict[str, set[date]]:
    nights = {r: set() for r in inp.ras}
    for d, rs in inp.prior_assignments.items():
        for r in rs:
            if r in nights:
                nights[r].add(d)
    return nights


def solve(inp: MonthInput) -> dict:
    problems = check_locks(inp)
    if problems:
        raise LockConflict(problems)
    ras, dates = inp.ras, inp.dates
    date_set = set(dates)
    before = prior_nights(inp)
    m = cp_model.CpModel()

    # x[r, d] = 1 if RA r is on duty the night of d. A variable exists only where the RA can work.
    # Blocked RA-nights get no variable (can_work), and locked ones are fixed on.
    x = {(r, d): m.new_bool_var(f"x_{r}_{d:%m%d}") for r in ras for d in dates if can_work(inp, r, d)}
    for r, d in inp.locked:
        m.add(x[r, d] == 1)

    def on(r, ds):
        return [x[r, d] for d in ds if (r, d) in x]

    # Coverage. short[d] counts uncovered RA-nights, so a draft always exists and the gaps can be diagnosed.
    short = {}
    for d in dates:
        short[d] = m.new_int_var(0, inp.coverage[d], f"short_{d:%m%d}")
        m.add(sum(on_r for r in ras for on_r in on(r, [d])) + short[d] == inp.coverage[d])

    for r in ras:
        # No back-to-back nights, including the first night of the month after last month's final night.
        for d in dates:
            pair = on(r, [d, d + timedelta(days=1)])
            if len(pair) == 2:
                m.add(sum(pair) <= 1)
        if dates[0] - timedelta(days=1) in before[r] and (r, dates[0]) in x:
            m.add(x[r, dates[0]] == 0)
        # At most 3 nights per Sunday-Saturday week, counting last month's nights in a week that crosses months.
        for ws in sorted({week_start(d) for d in dates}):
            week = [ws + timedelta(days=i) for i in range(7)]
            already = sum(1 for p in before[r] if week_start(p) == ws)
            terms = on(r, [d for d in week if d in date_set])
            if terms:
                m.add(sum(terms) <= max(0, MAX_NIGHTS_PER_WEEK - already))

    # Counts and balances
    share = {c: inp.share(c) for c in CATEGORIES}
    cnt, bal = {}, {}
    for r in ras:
        for c in CATEGORIES:
            cnt[r, c] = m.new_int_var(0, len(dates), f"cnt_{r}_{c}")
            m.add(cnt[r, c] == sum(on(r, [d for d in dates if inp.cat(d) == c])))
            prior = inp.prior_balance.get((r, c), 0.0) if inp.use_history else 0.0
            bal[r, c] = m.new_int_var(-BIG, BIG, f"bal_{r}_{c}")
            m.add(bal[r, c] == round(prior * SCALE) + SCALE * cnt[r, c] - round(share[c] * SCALE))

    def spread(values, name):
        hi = m.new_int_var(-BIG, BIG, f"{name}_hi")
        lo = m.new_int_var(-BIG, BIG, f"{name}_lo")
        m.add_max_equality(hi, values)
        m.add_min_equality(lo, values)
        return hi - lo

    outside = []
    for r in ras:
        for c in CATEGORIES:
            lo, hi = monthly_limit(share[c])
            under = m.new_int_var(0, lo, f"under_{r}_{c}")
            over = m.new_int_var(0, len(dates), f"over_{r}_{c}")
            m.add(under >= lo - cnt[r, c])
            m.add(over >= cnt[r, c] - hi)
            outside += [under, over]

    pref = {r: sum(x[r, d] for d in dates if (r, d) in x and inp.availability[(r, d)] == PREFERRED) for r in ras}
    pref_ras = [r for r in ras if any((r, d) in x and inp.availability[(r, d)] == PREFERRED for d in dates)]

    # Lexicographic stages: (label, expression, "min" or "max")
    stages = [("1 coverage: uncovered RA-nights", sum(short.values()), "min")]
    if inp.use_monthly_limit:
        stages.append(("2 monthly limit: nights outside even split +/-1", sum(outside), "min"))
    if inp.use_history:
        for c in CATEGORIES:
            stages.append((f"3 carry-forward: {c} balance gap (x{SCALE})", spread([bal[r, c] for r in ras], f"cum_{c}"), "min"))
    for c in CATEGORIES:
        stages.append((f"4 this month: {c} count gap", spread([cnt[r, c] for r in ras], f"mon_{c}"), "min"))
    if pref_ras:
        fewest = m.new_int_var(0, len(dates), "fewest_pref")
        for r in pref_ras:
            m.add(fewest <= pref[r])
        stages.append(("5 preferences: fewest Preferred nights for any RA", fewest, "max"))
        stages.append(("5 preferences: total Preferred nights", sum(pref[r] for r in pref_ras), "max"))
    total_bal = [bal[r, "weekend"] + bal[r, "weekday"] for r in ras]
    stages.append((f"6 tie-break: total balance gap (x{SCALE})", spread(total_bal, "total"), "min"))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = inp.time_limit_s
    solver.parameters.num_workers = inp.workers
    solver.parameters.random_seed = 4170
    log = []
    for label, expr, sense in stages:
        (m.minimize if sense == "min" else m.maximize)(expr)
        status = solver.solve(m)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise RuntimeError(f"stage '{label}' returned {solver.status_name(status)}")
        value = round(solver.objective_value)
        log.append((label, value, solver.status_name(status)))
        m.add(expr <= value) if sense == "min" else m.add(expr >= value)
        m.clear_hints()
        for var in x.values():
            m.add_hint(var, solver.value(var))

    assignments = {d: [r for r in ras if (r, d) in x and solver.value(x[r, d])] for d in dates}
    uncovered = {d: solver.value(short[d]) for d in dates if solver.value(short[d]) > 0}
    return {
        "assignments": assignments,
        "uncovered": uncovered,
        "stages": log,
        "share": share,
        "diagnosis": diagnose(inp, assignments, uncovered),
    }


def diagnose(inp: MonthInput, assignments: dict[date, list[str]], uncovered: dict[date, int]) -> list[dict]:
    """Label each uncovered night as a shortage or a rule conflict, and name what blocks each available RA.

    Stage 1 proved that no schedule leaves fewer RA-nights uncovered. So on a rule-conflict night, every
    available RA not on duty is blocked by a rule in the best schedule found.
    """
    on_duty = {**inp.prior_assignments, **assignments}
    issues = []
    for d, missing in sorted(uncovered.items()):
        need = inp.coverage[d]
        avail = [r for r in inp.ras if can_work(inp, r, d)]
        issue = {"date": d, "needed": need, "assigned": assignments[d], "uncovered": missing, "available": avail}
        if len(avail) < need:
            issue["type"] = "shortage"
            issue["reason"] = f"needs {need}, only {len(avail)} available"
        else:
            issue["type"] = "rule conflict"
            blocks = {}
            for r in avail:
                if r in assignments[d]:
                    continue
                why = []
                for nb in (d - timedelta(days=1), d + timedelta(days=1)):
                    if r in on_duty.get(nb, []):
                        why.append(f"on duty {nb:%b %d} (no back-to-back nights)")
                ws = week_start(d)
                week_n = sum(1 for k in range(7) if r in on_duty.get(ws + timedelta(days=k), []))
                if week_n >= MAX_NIGHTS_PER_WEEK:
                    why.append(f"already has {week_n} nights the week of {ws:%b %d} (max {MAX_NIGHTS_PER_WEEK})")
                blocks[r] = why or ["no rule found; re-run with a longer time limit"]
            issue["blocked_by"] = blocks
            issue["reason"] = f"{len(avail)} available for {need} spots, but the rules block them"
        issues.append(issue)
    return issues
