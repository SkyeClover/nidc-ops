import json
import re
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent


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
    env = dotenv_values(ROOT / ".env", interpolate=False)
    token = env.get("DISCORD_BOT_TOKEN")
    app = int(env["NIDC_APP_ID"])
    guild = int(env["NIDC_GUILD_ID"])
    if (
        not token
        or min(app, guild) < 10**16
        or app == guild
        or guild in [*data["ranks"], *data["pings"].values(), data["loa"], *certs]
    ):
        raise ValueError("Check .env and server.json")
    return data, certs, codes, guild, app, token
