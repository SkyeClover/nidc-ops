"""Pure mission vocabulary, briefing parsing and rendering limits.

No Discord imports here so configuration validation stays cheap and testable.
"""

import re
from datetime import datetime

from errors import Refuse

DIVISIONS = {
    "Combat": (
        "Strike Teams",
        "Armored Teams",
        "Troop Transport",
        "Fighter Pilots",
    ),
    "Medical": (
        "Medical Response Team",
        "Search and Rescue",
        "Onboard Medics",
    ),
    "Logistics": (
        "Supply & Transport",
        "Industrial Operations",
        "Merchants",
    ),
}

FIELDS = (
    "name",
    "division",
    "subdivision",
    "type",
    "priority",
    "location",
    "objectives",
    "personnel",
    "equipment",
    "time",
    "payout",
    "instructions",
)

LABELS = {name: name.replace("_", " ").title() for name in FIELDS}
LABEL_KEYS = {label.casefold(): field for field, label in LABELS.items()}

LIMITS = {
    "name": 90,
    "division": 200,
    "subdivision": 1000,
    "type": 80,
    "priority": 10,
    "location": 200,
    "objectives": 900,
    "personnel": 600,
    "equipment": 600,
    "time": 40,
    "payout": 120,
    "instructions": 900,
}

PRIORITIES = ("Low", "Normal", "High", "Critical")
MAX_BRIEF = 4000
MAX_REPORT = 900

STATUS_PENDING = "Pending Assignment"
STATUS_ASSIGNED = "Assigned"
STATUS_ACCEPTED = "Accepted"
STATUS_IN_PROGRESS = "In Progress"
STATUS_SUPPORT = "Support Requested"
STATUS_COMPLETED = "Completed"
STATUS_FAILED = "Failed"
STATUS_CANCELLED = "Cancelled"

STATUSES = (
    STATUS_PENDING,
    STATUS_ASSIGNED,
    STATUS_ACCEPTED,
    STATUS_IN_PROGRESS,
    STATUS_SUPPORT,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_CANCELLED,
)
TERMINAL = frozenset({STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED})

PRIORITY_ORDER = {value: index for index, value in enumerate(PRIORITIES)}

_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ]{0,24}?)\s*:\s?(.*)$")
_MENTION = re.compile(r"<@!?\d+>|<@&\d+>")
_EVERYONE = re.compile(r"@(everyone|here)", re.IGNORECASE)
_TIME = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::\d{2})?\s*(?:UTC|Z)?\s*$",
    re.IGNORECASE,
)


def sanitize_mentions(text):
    """Neutralise every mention form so mission prose can never ping a person."""

    text = _EVERYONE.sub(lambda m: "@\u200b" + m.group(1), text)
    return _MENTION.sub("[mention removed]", text)


def _plain(value, field):
    if not isinstance(value, str):
        raise Refuse(f"{LABELS[field]} must be text.")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise Refuse(f"{LABELS[field]} contains control characters.")
    value = sanitize_mentions(value).strip()
    if not value:
        raise Refuse(f"{LABELS[field]} is required.")
    if len(value) > LIMITS[field]:
        raise Refuse(f"{LABELS[field]} must be {LIMITS[field]} characters or fewer.")
    return value


def _route(division, subdivision):
    divisions, pairs = parse_route_selection(division, subdivision)
    return divisions[0], pairs[0][1]


def _split_list(value, separator, label):
    tokens = [token.strip() for token in str(value).split(separator)]
    if not tokens or any(not token for token in tokens):
        raise Refuse(f"{label} has an empty entry.")
    return tokens


def _division(name):
    wanted = str(name).strip().casefold()
    match = next((value for value in DIVISIONS if value.casefold() == wanted), None)
    if match is None:
        raise Refuse("Division must be Combat, Medical or Logistics.")
    return match


def _subdivision(division, name):
    wanted = str(name).strip().casefold()
    match = next(
        (value for value in DIVISIONS[division] if value.casefold() == wanted), None
    )
    if match is None:
        raise Refuse(f"Subdivision does not belong to {division}.")
    return match


def parse_route_selection(division_text, subdivision_text):
    """Parse one or more divisions/subdivisions.

    Division values are comma-separated. Subdivision values are semicolon-
    separated; each entry is either a bare subdivision (only valid when one
    division is selected) or ``Division/Subdivision``. Returns canonical
    ``(divisions, pairs)``.
    """

    divisions = []
    for token in _split_list(division_text, ",", "Division"):
        canonical = _division(token)
        if canonical not in divisions:
            divisions.append(canonical)
    raw_subs = _split_list(subdivision_text, ";", "Subdivision")
    pairs = []
    for token in raw_subs:
        if "/" in token:
            divider, sub_name = token.split("/", 1)
            selected = _division(divider)
            if selected not in divisions:
                raise Refuse(f"{selected} is not selected in Division.")
        else:
            if len(divisions) != 1:
                raise Refuse(
                    "Subdivision is ambiguous; use Division/Subdivision for multiple divisions."
                )
            selected = divisions[0]
            sub_name = token
        pair = (selected, _subdivision(selected, sub_name))
        if pair in pairs:
            raise Refuse("Subdivision is listed more than once.")
        pairs.append(pair)
    if not pairs:
        raise Refuse("At least one subdivision is required.")
    missing = [name for name in divisions if not any(pair[0] == name for pair in pairs)]
    if missing:
        raise Refuse("Division has no selected subdivision: " + ", ".join(missing) + ".")
    order = {name: index for index, name in enumerate(divisions)}
    pairs.sort(key=lambda pair: order[pair[0]])
    return divisions, pairs


def canonical_route_text(divisions, pairs):
    if len(divisions) == 1:
        return divisions[0], "; ".join(pair[1] for pair in pairs)
    return (
        ", ".join(divisions),
        "; ".join(f"{division}/{subdivision}" for division, subdivision in pairs),
    )


def route_pairs(division_text, subdivision_text):
    """Return canonical ``(division, subdivision)`` pairs from stored text."""

    _divisions, pairs = parse_route_selection(division_text, subdivision_text)
    return pairs


def parse_time(value):
    match = _TIME.match(value) if isinstance(value, str) else None
    if not match:
        raise Refuse("Time must be a real UTC value like 2027-01-10 19:30.")
    try:
        when = datetime.strptime(f"{match[1]} {match[2]}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise Refuse("Time must be a real UTC value like 2027-01-10 19:30.")
    return when.strftime("%Y-%m-%d %H:%M UTC")


def parse_briefing(text):
    """Parse the labelled twelve-field briefing. Strict about shape and values."""

    if not isinstance(text, str) or not text.strip():
        raise Refuse("Paste the labelled twelve-field mission briefing.")
    if len(text) > MAX_BRIEF:
        raise Refuse(f"Briefing must be {MAX_BRIEF} characters or fewer.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    values = {}
    order = []
    current = None
    for line in text.split("\n"):
        match = _LABEL.match(line)
        if match:
            key = match.group(1).strip().casefold()
            field = LABEL_KEYS.get(key)
            if field is None:
                raise Refuse(f"Unknown briefing label: {match.group(1).strip()}.")
            if field in values:
                raise Refuse(f"Duplicate briefing label: {LABELS[field]}.")
            values[field] = match.group(2).strip()
            order.append(field)
            current = field
            continue
        if current is None:
            if line.strip():
                raise Refuse("Start the briefing with a labelled field, for example Name:.")
            continue
        values[current] += "\n" + line
    if not order:
        raise Refuse("Start the briefing with a labelled field, for example Name:.")
    missing = [LABELS[f] for f in FIELDS if f not in values]
    if missing:
        raise Refuse("Missing briefing fields: " + ", ".join(missing) + ".")
    fields = {field: _plain(values[field], field) for field in FIELDS}
    divisions, pairs = parse_route_selection(
        fields["division"], fields["subdivision"]
    )
    fields["division"], fields["subdivision"] = canonical_route_text(divisions, pairs)
    priority = fields["priority"].casefold()
    canonical = next((p for p in PRIORITIES if p.casefold() == priority), None)
    if canonical is None:
        raise Refuse("Priority must be Low, Normal, High or Critical.")
    fields["priority"] = canonical
    fields["time"] = parse_time(fields["time"])
    return fields


def validate_embed(embed):
    """Enforce Discord's embed limits before any message is sent or edited."""

    if not isinstance(embed, dict):
        raise Refuse("Briefing renderer produced an invalid embed.")
    title = embed.get("title", "")
    description = embed.get("description", "")
    footer = (embed.get("footer") or {}).get("text", "")
    if len(title) > 256 or len(description) > 4096 or len(footer) > 2048:
        raise Refuse("Briefing exceeds Discord embed text limits.")
    fields = embed.get("fields", [])
    if len(fields) > 25:
        raise Refuse("Briefing exceeds Discord embed field count.")
    total = len(title) + len(description) + len(footer)
    for field in fields:
        name = field.get("name", "")
        value = field.get("value", "")
        if len(name) > 256 or len(value) > 1024:
            raise Refuse("Briefing field exceeds Discord embed limits.")
        total += len(name) + len(value)
    if total > 6000:
        raise Refuse("Briefing exceeds Discord's 6000-character embed total.")
    return embed
