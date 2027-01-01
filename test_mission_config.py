"""Mission wiring checks using only the sample configuration."""

import copy
import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import ops
import settings

HERE = Path(__file__).resolve().parent
MISSION_COMMANDS = {"mission", "missionstatus", "missioncancel", "missionretry"}


def sample():
    cfg = json.loads((HERE / "server.example.json").read_text())
    cfg["missions"] = json.loads((HERE / "missions.example.json").read_text())
    return cfg


def load_enabled_bot():
    """Import a second copy of ops with the sample missions block enabled."""
    loaded = list(settings.load(False))
    loaded[0] = sample()
    spec = importlib.util.spec_from_file_location("ops_with_missions", HERE / "ops.py")
    module = importlib.util.module_from_spec(spec)
    with patch.object(settings, "load", return_value=tuple(loaded)):
        spec.loader.exec_module(module)
    return module


def names(module):
    return {c.name for c in module.tree.get_commands(guild=module.scope)}


class Validation(unittest.TestCase):
    def test_sample_missions_fit_the_sample_server(self):
        settings.validate(sample())

    def test_sample_ids_are_refused_live(self):
        with self.assertRaises(ValueError):
            settings.validate(sample(), live=True)

    def test_bad_configurations_are_refused(self):
        cases = {
            "duplicate base channel": lambda c: c.update(control_channel=c["log_channel"]),
            "reuses the audit log": lambda c: c.update(headquarters_channel=115),
            "route reuses a rank": lambda c: c["routes"]["Combat"]["Strike Teams"].update(role=107),
            "cross-division channel": lambda c: c["routes"]["Medical"]["Onboard Medics"].update(channel=611),
            "missing subdivision": lambda c: c["routes"]["Combat"].pop("Armored Teams"),
            "unknown division": lambda c: c["routes"].update(Science={}),
            "plain intake not boolean": lambda c: c.update(allow_plain_intake="yes"),
            "unknown setting": lambda c: c.update(database="x"),
            "unknown audience channel": lambda c: c["audience_roles"].update({"999": [107]}),
            "audience role not numeric": lambda c: c["audience_roles"].update({"501": ["107"]}),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                broken = copy.deepcopy(sample())
                mutate(broken["missions"])
                with self.assertRaises(ValueError):
                    settings.validate(broken)


class Wiring(unittest.IsolatedAsyncioTestCase):
    def test_disabled_by_default(self):
        self.assertIsNone(ops.MISSIONS)
        self.assertFalse(names(ops) & MISSION_COMMANDS)
        self.assertFalse(ops.client.intents.guild_messages)
        self.assertFalse(ops.client.intents.message_content)

    async def test_enabled_bot_adds_only_mission_commands(self):
        bot = load_enabled_bot()
        self.assertEqual(names(bot), names(ops) | MISSION_COMMANDS)
        self.assertTrue(bot.client.intents.guild_messages)
        self.assertFalse(bot.client.intents.message_content)
        self.assertFalse(bot.client.intents.members)

    def test_plain_intake_needs_message_content(self):
        cfg = dict(sample()["missions"], allow_plain_intake=True)
        self.assertTrue(ops.intents_for(cfg).message_content)

    async def test_guild_messages_reach_missions_and_dms_do_not(self):
        bot = load_enabled_bot()
        bot.client.mission_service = object()
        with (
            patch.object(bot.missions, "handle_message", new=AsyncMock()) as handle,
            patch.object(bot.dispatch, "route", new=AsyncMock()) as route,
        ):
            await bot.client.on_message(NS(guild=None))
            handle.assert_not_awaited()
            await bot.client.on_message(NS(guild=object()))
            handle.assert_awaited_once()
            self.assertEqual(route.await_count, 2)


if __name__ == "__main__":
    unittest.main()
