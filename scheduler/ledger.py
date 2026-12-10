"""Rule checks and the fairness ledger, written separately from the solver.

check_rules() takes any schedule (the solver's draft, a GRD-edited calendar, or a real hand-made one) and
lists every rule it breaks. month_ledger() computes each RA's counts, balances and Preferred nights. Neither
function uses the CP-SAT model, so they act as an independent check on it.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from .model import AVAILABLE, CATEGORIES, MAX_NIGHTS_PER_WEEK, PREFERRED, MonthInput, week_start


def check_rules(inp: MonthInput, assignments: dict[date, list[str]]) -> list[str]:
    problems = []
    on_duty = {**inp.prior_assignments, **assignments}
    for d in inp.dates:
        rs = assignments.get(d, [])
        if len(rs) != inp.coverage[d]:
            problems.append(f"{d}: {len(rs)} on duty, {inp.coverage[d]} needed")
        if len(set(rs)) != len(rs):
            problems.append(f"{d}: an RA is listed twice")
        for r in rs:
            if inp.availability.get((r, d)) not in (PREFERRED, AVAILABLE):
                problems.append(f"{d}: {r} assigned on an Unavailable date")
            if (r, d) in inp.blocked:
                problems.append(f"{d}: {r} assigned on a date the GRD blocked")
            if r in on_duty.get(d - timedelta(days=1), []):
                problems.append(f"{d}: {r} also on duty {d - timedelta(days=1)} (back-to-back)")
    for r, d in inp.locked:
        if r not in assignments.get(d, []):
            problems.append(f"{d}: locked assignment for {r} is missing")
    for ws in sorted({week_start(d) for d in inp.dates}):
        for r in inp.ras:
            n = sum(1 for k in range(7) if r in on_duty.get(ws + timedelta(days=k), []))
            if n > MAX_NIGHTS_PER_WEEK:
                problems.append(f"week of {ws}: {r} has {n} nights (max {MAX_NIGHTS_PER_WEEK})")
    return problems


def month_ledger(inp: MonthInput, assignments: dict[date, list[str]]) -> dict[str, dict]:
    """Counts, new cumulative balances, Preferred nights granted and flags for each RA."""
    share = {c: inp.share(c) for c in CATEGORIES}
    rows = {}
    for r in inp.ras:
        mine = [d for d in inp.dates if r in assignments.get(d, [])]
        row = {"count": {}, "balance": {}, "flags": []}
        for c in CATEGORIES:
            n = sum(1 for d in mine if inp.cat(d) == c)
            row["count"][c] = n
            prior = inp.prior_balance.get((r, c), 0.0)
            bal = round(prior + n - share[c], 4)
            row["balance"][c] = bal if abs(bal) >= 0.005 else 0.0    # avoid printing -0.00
            n_avail = sum(1 for d in inp.dates if inp.cat(d) == c and inp.coverage[d] > 0
                          and inp.availability.get((r, d)) in (PREFERRED, AVAILABLE))
            if n < math.floor(share[c]) and n_avail < math.floor(share[c]):
                row["flags"].append(f"{c} below even split: only {n_avail} {c} nights available")
            elif n < math.floor(share[c]):
                row["flags"].append(f"{c} below even split: started the month at {prior:+.2f}")
            elif n > math.ceil(share[c]):
                row["flags"].append(f"{c} above even split: started the month at {prior:+.2f}")
        row["preferred"] = sum(1 for d in mine if inp.availability.get((r, d)) == PREFERRED)
        row["preferred_marked"] = sum(1 for d in inp.dates if inp.availability.get((r, d)) == PREFERRED)
        row["assigned"] = len(mine)
        rows[r] = row
    return rows


def format_ledger(inp: MonthInput, ledger: dict[str, dict], title: str, show_preferred: bool = True) -> str:
    share = {c: inp.share(c) for c in CATEGORIES}
    pref_head = f"{'Preferred granted':<20}" if show_preferred else ""
    lines = [title,
             f"Even share per RA: weekday {share['weekday']:.2f}, weekend {share['weekend']:.2f}",
             f"{'RA':<6}{'Weekday':>8}{'Weekend':>8}{'Total':>6}   {'Wkday bal':>9}{'Wkend bal':>10}   "
             f"{pref_head}Flags"]
    for r in inp.ras:
        row = ledger[r]
        c = row["count"]
        b = row["balance"]
        pref = f"{row['preferred']} of {row['assigned']} nights" if show_preferred else ""
        lines.append(f"{r:<6}{c['weekday']:>8}{c['weekend']:>8}{c['weekday'] + c['weekend']:>6}   "
                     f"{b['weekday']:>+9.2f}{b['weekend']:>+10.2f}   {pref:<{20 if show_preferred else 0}}"
                     f"{'; '.join(row['flags'])}")
    for c in ("weekday", "weekend"):
        vals = [ledger[r]["balance"][c] for r in inp.ras]
        lines.append(f"{c.capitalize()} balance gap (highest - lowest): {max(vals) - min(vals):.2f}")
    return "\n".join(lines)


def format_calendar(inp: MonthInput, assignments: dict[date, list[str]], title: str) -> str:
    """A Sunday-Saturday grid. Weekend nights are marked with *. Nights with no coverage (breaks) show 'break'."""
    def who(d):
        if inp.coverage[d] == 0:
            return "break"
        return "/".join(assignments.get(d, [])) or "--"
    cells = {d: f"{d.day:>2}{'*' if inp.cat(d) == 'weekend' else ' '}{who(d)}" for d in inp.dates}
    width = max(len(s) for s in cells.values()) + 1
    lines = [title, "".join(f"{h:<{width}}" for h in ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"))]
    ws = week_start(inp.dates[0])
    while ws <= inp.dates[-1]:
        row = [cells.get(ws + timedelta(days=k), "") for k in range(7)]
        lines.append("".join(f"{s:<{width}}" for s in row).rstrip())
        ws += timedelta(days=7)
    return "\n".join(lines)
