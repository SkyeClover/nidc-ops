import json
import re
from pathlib import Path

from dotenv import dotenv_values

from mission_spec import DIVISIONS

ROOT = Path(__file__).resolve().parent

MISSION_KEYS = {
    "control_channel",
    "log_channel",
    "headquarters_channel",
    "headquarters_ping",
    "allow_plain_intake",
    "audience_roles",
    "command_roles",
    "field_lead_roles",
    "routes",
}


def _mission_ids(data, ranks, live):
    """Validate the optional missions block and return its new numeric IDs."""

    mission = data.get("missions")
    if mission is None:
        return []
    if not isinstance(mission, dict):
        raise ValueError("missions must be an object")  # noqa: TRY004 - config API uses ValueError
    if set(mission) - MISSION_KEYS:
        raise ValueError("Unknown missions setting")
    required = MISSION_KEYS - {"headquarters_ping", "allow_plain_intake", "audience_roles"}
    if required - set(mission):
        raise ValueError("Incomplete missions configuration")
    if type(mission.get("allow_plain_intake", False)) is not bool:
        raise ValueError("allow_plain_intake must be a boolean")
    command = mission["command_roles"]
    leads = mission["field_lead_roles"]
    for name, values, floor in (
        ("command_roles", command, 6),
        ("field_lead_roles", leads, 4),
    ):
        if (
            not isinstance(values, list)
            or not values
            or any(type(v) is not int for v in values)
            or len(set(values)) != len(values)
            or not set(values) <= set(ranks[floor:])
        ):
            raise ValueError(f"{name} must be distinct R-{floor + 1:02d}+ rank IDs")
    routes = mission["routes"]
    if not isinstance(routes, dict) or set(routes) != set(DIVISIONS):
        raise ValueError("missions routes must cover Combat, Medical and Logistics")
    base_ids = [
        mission["control_channel"],
        mission["log_channel"],
        mission["headquarters_channel"],
    ]
    if "headquarters_ping" in mission:
        base_ids.append(mission["headquarters_ping"])
    if len(set(base_ids)) != len(base_ids):
        raise ValueError("Mission channels and headquarters ping must be distinct")
    route_owners = {}
    for division, subdivisions in DIVISIONS.items():
        if not isinstance(routes[division], dict) or set(routes[division]) != set(subdivisions):
            raise ValueError(f"missions routes for {division} are incomplete")
        for sub in subdivisions:
            route = routes[division][sub]
            if not isinstance(route, dict) or set(route) != {"role", "channel"}:
                raise ValueError("Each mission route needs exactly role and channel")
            for ident in (route["role"], route["channel"]):
                if ident in base_ids:
                    raise ValueError("Mission route IDs must not reuse base mission IDs")
                owner = route_owners.get(ident)
                if owner is not None and owner != division:
                    raise ValueError("A mission route ID cannot be shared across divisions")
                route_owners[ident] = division
    all_ids = [*base_ids, *route_owners]
    mission_channels = {mission["control_channel"], mission["log_channel"], mission["headquarters_channel"]}
    mission_channels |= {
        route["channel"]
        for division in DIVISIONS
        for route in routes[division].values()
    }
    audience = mission.get("audience_roles", {})
    if not isinstance(audience, dict):
        raise ValueError("audience_roles must be an object")  # noqa: TRY004
    known_channels = {str(channel_id) for channel_id in mission_channels}
    other_channels = set(data.get("channels", {}).values())
    for channel_key, role_ids in audience.items():
        if str(channel_key) not in known_channels:
            raise ValueError("audience_roles keys must be mission channel IDs")
        if (
            not isinstance(role_ids, list)
            or not role_ids
            or any(type(role_id) is not int for role_id in role_ids)
            or len(set(role_ids)) != len(role_ids)
            or (live and any(len(str(role_id)) < 17 for role_id in role_ids))
        ):
            raise ValueError("audience_roles values must be distinct role IDs")
        if set(role_ids) & (mission_channels | other_channels):
            raise ValueError("audience_roles cannot contain channel IDs")
    if any(
        type(i) is not int
        or not 0 < i < 2**64
        or (live and len(str(i)) < 17)
        for i in all_ids
    ):
        raise ValueError("Use distinct numeric Discord IDs for missions")
    return all_ids


def validate(data, live=False):
    ranks = data["ranks"]
    p = data["pings"]
    channels = data["channels"]
    if (
        len(ranks) != 10
        or set(p) != {"contract", "training", "industrial"}
        or set(channels) != {"log", "aar", "bridge"}
    ):
        raise ValueError("Expected ten ranks, three pings and three channels")
    certs = {int(k): v for k, v in data["certifications"].items()}
    codes = {}
    for key, name in certs.items():
        m = re.fullmatch(r".+ \(([A-Z0-9]+)\)", name)
        if not m or m[1] in codes or len(name) > 100:
            raise ValueError("Expected unique certificate codes in parentheses")
        codes[m[1]] = key
    if not {"IC", "EC"} <= codes.keys():
        raise ValueError("IC and EC required")
    ids = [
        *ranks,
        *p.values(),
        data["loa"],
        *channels.values(),
        *certs,
        *([data["recruit"]] if "recruit" in data else []),
        *_mission_ids(data, ranks, live),
    ]
    if len(set(ids)) != len(ids) or any(
        type(i) != int or not 0 < i < 2**64 or (live and len(str(i)) < 17) for i in ids
    ):
        raise ValueError("Use distinct numeric Discord IDs; replace sample values")
    return certs, codes


def load(live):
    data = json.loads(
        (ROOT / ("server.json" if live else "server.example.json")).read_text(
            encoding="utf8"
        )
    )
    certs, codes = validate(data, live)
    if not live:
        return data, certs, codes, 1, 2, None
    mission_ids = _mission_ids(data, data["ranks"], True)
    env = dotenv_values(ROOT / ".env", interpolate=False)
    token = env.get("DISCORD_BOT_TOKEN")
    app = int(env["NIDC_APP_ID"])
    guild = int(env["NIDC_GUILD_ID"])
    if (
        not token
        or min(app, guild) < 10**16
        or app == guild
        or guild in [
            *data["ranks"],
            *data["pings"].values(),
            data["loa"],
            *certs,
            *mission_ids,
        ]
        or app in mission_ids
    ):
        raise ValueError("Check .env and server.json")
    return data, certs, codes, guild, app, token
