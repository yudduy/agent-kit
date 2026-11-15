
import math
import re
import textwrap
import time
from datetime import date

_UNSAFE = re.compile(
    r"[/\\_`<>{}\[\]=@]|https?:|www\.|\b[0-9a-f]{8,}\b|"
    r"\b\w+\([^)]*\)|\b(?:Traceback|DEBUG|INFO|ERROR|sha256|stdout|stderr)\b|"
    r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b",
    re.IGNORECASE,
)


def _text(value, fallback, limit=100, hidden=()):
    if not isinstance(value, str):
        return fallback
    value = value.strip()
    if (not value or not value.isascii() or _UNSAFE.search(value)
            or any(ord(c) < 32 for c in value)
            or any(token and token in value for token in hidden)):
        return fallback
    if len(value) > limit:
        value = value[:limit - 1].rsplit(" ", 1)[0] + "…"
    return value


def _label(index):
    result = ""
    while index >= 0:
        result = chr(65 + index % 26) + result
        index = index // 26 - 1
    return result


def _summary(item, fallback):
    brief = item.get("brief")
    summary = brief.get("summary", {}) if isinstance(brief, dict) else {}
    if not isinstance(summary, dict):
        return fallback
    hidden = (str(item.get("id", "")),)
    idea = _text(summary.get("idea"), "", 60, hidden)
    change = _text(summary.get("change"), "", 120, hidden)
    if not idea or len(idea.split()) > 6 or not change:
        return fallback
    return textwrap.shorten(f"{idea.rstrip('.')}. {change}", width=130, placeholder="…")


def _decision(item, ask, label):
    hidden = (str(item.get("id", "")),)
    problem = _text(ask.get("problem"), "Choose how to continue", 90, hidden)
    options = ask.get("options")
    if not isinstance(options, list) or not 2 <= len(options) <= 3:
        options = ["Continue with the recommendation", "Pause for review"]
    options = [_text(option, f"Review choice {i}", 65, hidden)
               for i, option in enumerate(options, 1)]
    recommendation = ask.get("recommend", 1)
    if type(recommendation) is not int or not 1 <= recommendation <= len(options):
        recommendation = 1
    reason = _text(ask.get("reason"), "it is the suggested next step", 80, hidden)
    message = f"{label}: {problem.rstrip('.')}. "
    message += " ".join(f"{i}: {option.rstrip('.')}." for i, option in enumerate(options, 1))
    message += f" Recommend {recommendation} because {reason.rstrip('.')}."
    deadline = ask.get("default_by")
    if item.get("class") != "one-way" and (item.get("brief") or {}).get("class") != "one-way" and isinstance(deadline, str):
        try:
            if date.fromisoformat(deadline).isoformat() == deadline:
                message += f" Default if no answer by {deadline}: {recommendation}."
        except ValueError:
            pass
    return textwrap.wrap(message, width=132, initial_indent="- ", subsequent_indent="  ")


def _pending(item):
    asks = item.get("asks", [])
    answered = set()
    for answer in item.get("answers", []):
        if not isinstance(answer, dict) or answer.get("author") != "duy":
            continue
        match = re.fullmatch(r"\s*([A-Z])\s*([1-3])\s*", str(answer.get("text", "")))
        if match:
            answered.add((match[1], int(match[2])))
    pending = []
    for index, ask in enumerate(asks):
        if not isinstance(ask, dict):
            pending.append({})
            continue
        letter = ask.get("letter", _label(index))
        options = ask.get("options", [])
        if not any(key == letter and choice <= len(options) for key, choice in answered):
            pending.append(ask)
    if not asks and item.get("state") == "awaiting-duy":
        pending.append({})
    return pending


def render(items: list[dict], previous: str | None = None, now: float | None = None) -> str:
    """Return at most 40 lines; identical full digests produce no new output."""
    now = time.time() if now is None else now
    groups = {name: [] for name in ("Needs you", "Done (checked)", "Blocked", "Status unknown")}
    active = 0
    for item in items:
        state = item.get("state", "")
        if state == "done-checked":
            groups["Done (checked)"].append(item)
        elif state == "blocked":
            groups["Blocked"].append(item)
        elif _pending(item):
            groups["Needs you"].append(item)
        else:
            heartbeat = item.get("heartbeat")
            if heartbeat is None:
                heartbeat = item.get("ask", {}).get("at", now)
            if (state == "unknown" or not isinstance(heartbeat, (int, float)) or not math.isfinite(heartbeat)
                    or now - heartbeat > 7200):
                groups["Status unknown"].append(item)
            else:
                active += 1

    lines = []
    ask_count = 0
    for heading, members in groups.items():
        lines.append(f"## {heading}")
        rows = []
        if heading == "Needs you":
            pending = [(item, ask) for item in members for ask in _pending(item)]
            for item, ask in pending[:3]:
                ask = ask if isinstance(ask, dict) else {}
                letter = ask.get("letter", "")
                if not isinstance(letter, str) or not re.fullmatch(r"[A-Z]", letter):
                    letter = _label(ask_count)
                rows.append(_decision(item, ask, letter))
                ask_count += 1
            remaining = len(pending) - len(rows)
        else:
            fallback = {"Done (checked)": "Work completed.", "Blocked": "Work needs help.",
                        "Status unknown": "No recent update."}[heading]
            for item in members[:5]:
                text = _summary(item, fallback)
                rows.append(textwrap.wrap(text, width=132, initial_indent="- ", subsequent_indent="  "))
            remaining = len(members) - len(rows)
        for row in rows:
            lines.extend(row)
        if remaining:
            lines.append(f"- +{remaining} more waiting")
        elif not rows:
            lines.append("- None")
    lines.extend(("## In progress", f"- {active}"))
    rendered = "\n".join(lines)
    return "" if rendered == previous else rendered
