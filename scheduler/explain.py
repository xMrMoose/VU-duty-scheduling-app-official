"""GenAI step: a Groq-hosted LLM writes a short note for the GRD about a draft schedule.

The optimizer makes every assignment. The LLM only explains the result from a JSON of facts. Before the note
is shown, check_note() confirms that every number and name in it appears in those facts. If any don't, the
LLM gets one retry with the problems listed. If that also fails, the app shows the GRD table without a note.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

from .model import CATEGORIES, MonthInput

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
# Local runs: put GROQ_API_KEY in a .env file in the app folder (gitignored). Deployed apps use the Connect Cloud secret.
LOCAL_KEY_FILE = Path(__file__).resolve().parents[1] / ".env"

SYSTEM_PROMPT = """You write a short note for a Graduate Resident Director (GRD) who supervises a team of Resident Assistants (RAs).
An optimizer has already produced a draft duty schedule. Explain the draft using ONLY the JSON facts you are given.

Rules:
- Never change, suggest, or invent assignments. Never invent names, dates, or numbers.
- Copy numbers exactly as written in the facts (for example -0.60, 3, "4 of 6").
- Weekend nights are Friday and Saturday. A balance is nights worked minus fair share, summed across months.
  A negative balance means the RA has worked less than their share so far.
- Break nights are scheduled separately and are not part of this draft. Do not discuss them.
- An RA is above or below the even split ONLY if one of their flags says so. even_split_nights gives the
  counts that count as even. Never describe an RA without a flag as above or below the even split.
- Refer to each RA by name. Never use he, she, him, her, his or hers; repeat the name or use they.
- Cover, in this order: (1) whether every night is covered, and if not, each uncovered night and its cause;
  (2) each flagged RA and why, using the flag and the starting balance; (3) the RA or RAs with the fewest
  Preferred nights granted.
- Explain in plain words, in this style: "<RA> has <n> weekend nights, more than an even split, because <RA>
  started the month at <balance>, behind on weekend duty."
- Write 3 to 6 bullet points, under 130 words in total. Plain language, no headings, no bold."""

HUMAN_PROMPT = "Facts (JSON):\n{facts}"


def _signed(v: float) -> str:
    return f"{v:+.2f}"


def build_facts(inp: MonthInput, result: dict, ledger: dict, team: str, month: str) -> dict:
    share = result["share"]
    ras = []
    for r in inp.ras:
        row = ledger[r]
        ras.append({
            "ra": r,
            "weekday_nights": row["count"]["weekday"],
            "weekend_nights": row["count"]["weekend"],
            "weekday_balance_start": _signed(inp.prior_balance.get((r, "weekday"), 0.0)),
            "weekday_balance_end": _signed(row["balance"]["weekday"]),
            "weekend_balance_start": _signed(inp.prior_balance.get((r, "weekend"), 0.0)),
            "weekend_balance_end": _signed(row["balance"]["weekend"]),
            "preferred_granted": f"{row['preferred']} of {row['assigned']}",
            "flags": row["flags"],
        })
    uncovered = [{
        "night": f"{i['date']:%a %b} {i['date'].day}",
        "cause": i["type"],
        "detail": i["reason"],
        "assigned": i["assigned"],
        "blocked_by": i.get("blocked_by", {}),
    } for i in result["diagnosis"]]
    def even_split(s):
        lo, hi = math.floor(s), math.ceil(s)
        return str(lo) if lo == hi else f"{lo} or {hi}"

    return {
        "team": team,
        "month": month,
        "even_share_per_ra": {c: f"{share[c]:.2f}" for c in CATEGORIES},
        "even_split_nights": {c: even_split(share[c]) for c in CATEGORIES},
        "all_nights_covered": not result["uncovered"],
        "uncovered_nights": uncovered,
        "ras": ras,
    }


_NUM = re.compile(r"(?<![\w.])[-+\u2212]?\d+(?:\.\d+)?")
_WORD = re.compile(r"[A-Z][a-zA-Z'\-]+")
_PRONOUN = re.compile(r"\b(he|she|him|her|his|hers)\b", re.IGNORECASE)
_COMMON = {"the", "all", "every", "each", "no", "none", "both", "this", "these", "only", "most", "some", "there", "they",
           "their", "in", "on", "for", "with", "after", "because", "since", "overall", "also", "everyone", "nobody", "coverage"}
_ALWAYS_OK = {
    "GRD", "RA", "RAs", "Friday", "Saturday", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday",
    "Fri", "Sat", "Sun", "Mon", "Tue", "Wed", "Thu", "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December", "Jan", "Feb", "Mar", "Apr", "Jun", "Jul", "Aug", "Sep",
    "Sept", "Oct", "Nov", "Dec", "Preferred", "Available", "Unavailable", "Weekend", "Weekday", "All", "Every", "No",
}


def _numbers(text: str) -> set[float]:
    return {round(abs(float(n.replace("\u2212", "-"))), 2) for n in _NUM.findall(text)}


def check_note(note: str, facts: dict) -> list[str]:
    """Problems with the note, checked line by line.

    - Numbers: a line that names RAs may only use numbers from those RAs' rows and the team-wide facts.
      A line that names no RA may use any number in the facts.
    - Names: a capitalized word must be an RA, a word from the facts, or a calendar or role word. At the start of a
      sentence, any word the facts or the prompt already use (in any case) is also accepted.
    - Pronouns: he, she, him, her, his and hers are rejected.
    """
    rows = {row["ra"]: row for row in facts["ras"]}
    team_wide = {k: v for k, v in facts.items() if k != "ras"}
    team_nums = _numbers(json.dumps(team_wide)) | {0.0}
    all_nums = _numbers(json.dumps(facts)) | {0.0}
    fact_text = json.dumps(facts)
    allowed_words = set(_WORD.findall(fact_text)) | _ALWAYS_OK
    vocabulary = {w.lower() for w in re.findall(r"[A-Za-z']+", fact_text + " " + SYSTEM_PROMPT)} | _COMMON
    clean = note.replace("**", "").replace("\u2212", "-").replace("\u2019", "'")
    problems = []
    for line in clean.splitlines():
        body = line.lstrip(" -*\u2022\t")
        if not body.strip():
            continue
        named = [r for r in rows if re.search(rf"\b{re.escape(r)}\b", body)]
        ok_nums = team_nums | set().union(*(_numbers(json.dumps(rows[r])) for r in named)) if named else all_nums
        for n in sorted(_numbers(body) - ok_nums):
            who = ", ".join(named) if named else "anyone"
            problems.append(f"number {n:g} does not match the facts for {who}: \"{body.strip()}\"")
        for m in _WORD.finditer(body):
            word = m.group().split("'")[0]
            if word in allowed_words:
                continue
            start_of_sentence = m.start() == 0 or body[:m.start()].rstrip().endswith((".", ":", ";", "!", "?", "("))
            if not (start_of_sentence and word.lower() in vocabulary):
                problems.append(f"name or term '{word}' is not in the facts")
    for p in _PRONOUN.findall(clean):
        problems.append(f"uses the pronoun '{p}'; refer to RAs by name or as they")
    return sorted(set(problems))


def _api_key() -> str:
    key = os.getenv("GROQ_API_KEY")
    if not key and LOCAL_KEY_FILE.exists():
        from dotenv import load_dotenv
        load_dotenv(LOCAL_KEY_FILE)
        key = os.getenv("GROQ_API_KEY")
    if not key:
        raise RuntimeError("GROQ_API_KEY is not set (Connect Cloud secret, environment variable, or a .env file in the app folder)")
    return key


def write_note(facts: dict, retries: int = 1) -> dict:
    """Ask the LLM for a note and check it. Returns the note, any problems, and the attempts made."""
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_groq import ChatGroq

    # gpt-oss is a reasoning model: at its default effort it can spend the whole reply on reasoning and return no
    # note at all, so ask for low effort and leave room for the note.
    extra = {"reasoning_effort": "low"} if "gpt-oss" in MODEL else {}
    llm = ChatGroq(model=MODEL, api_key=_api_key(), temperature=0, max_tokens=4096, **extra)
    chain = ChatPromptTemplate.from_messages([("system", SYSTEM_PROMPT), ("human", "{request}")]) | llm | StrOutputParser()
    request = HUMAN_PROMPT.format(facts=json.dumps(facts, indent=2))
    attempts = []
    for _ in range(retries + 1):
        note = chain.invoke({"request": request}).strip()
        problems = check_note(note, facts) if note else ["the model returned no text"]
        attempts.append({"note": note, "problems": problems})
        if not problems:
            break
        request = (HUMAN_PROMPT.format(facts=json.dumps(facts, indent=2))
                   + "\n\nYour previous note had these problems. Rewrite it using only the facts:\n- "
                   + "\n- ".join(problems))
    final = attempts[-1]
    return {"note": final["note"] if not final["problems"] else None, "problems": final["problems"],
            "attempts": attempts, "model": MODEL}
