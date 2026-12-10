"""Campus catalog (areas, buildings, staff teams) and the residence-hall calendar, turned into nightly coverage."""
from __future__ import annotations

import calendar
import json
from datetime import date, timedelta
from pathlib import Path

from .model import category

DATA = Path(__file__).resolve().parents[1] / "data"


def load_campus() -> dict:
    return json.loads((DATA / "campus.json").read_text(encoding="utf-8"))


def staff_team(team_id: str) -> dict:
    for team in load_campus()["staff_teams"]:
        if team["id"] == team_id:
            return team
    raise KeyError(f"no staff team with id {team_id!r}")


def missing_setup(team: dict) -> list[str]:
    """Coverage counts not provided yet. A staff can't be scheduled until this is empty."""
    labels = {"weekday_coverage": "weekday coverage", "weekend_coverage": "weekend coverage"}
    return [label for key, label in labels.items() if team.get(key) is None]


def load_hall_calendar(name: str = "hall_calendar_2026_27.json") -> dict:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def month_dates(year: int, month: int) -> list[date]:
    return [date(year, month, d) for d in range(1, calendar.monthrange(year, month)[1] + 1)]


def closed_nights(hall_calendar: dict, through: date) -> dict[date, str]:
    """Nights with no duty because the halls are closed, mapped to the closure's name."""
    closed = {}
    for c in hall_calendar["closures"]:
        d = date.fromisoformat(c["close"])
        end = date.fromisoformat(c["reopen"]) - timedelta(days=1) if c["reopen"] else through
        while d <= end:
            closed[d] = c["name"]
            d += timedelta(days=1)
    return closed


def extra_weekend_nights(hall_calendar: dict) -> set[date]:
    """Nights outside Friday/Saturday that count as weekend nights (for example the Sunday before Labor Day)."""
    return {date.fromisoformat(x["date"]) for x in hall_calendar.get("extra_weekend_nights", [])}


def month_coverage(team: dict, dates: list[date], hall_calendar: dict,
                   overrides: dict[date, int] | None = None) -> dict[date, int]:
    """RAs needed each night: the team's weekday or weekend count, 0 when halls are closed, then any overrides."""
    if missing_setup(team):
        raise ValueError(f"{team['name']} is missing {' and '.join(missing_setup(team))}")
    closed = closed_nights(hall_calendar, dates[-1])
    extra = extra_weekend_nights(hall_calendar)
    cov = {}
    for d in dates:
        if d in closed:
            cov[d] = 0
        else:
            cov[d] = team["weekend_coverage"] if category(d, extra) == "weekend" else team["weekday_coverage"]
    cov.update(overrides or {})
    return cov
