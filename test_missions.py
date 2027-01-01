import json
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path

import missions
from errors import Refuse
from missions import (
    LABELS,
    LIMITS,
    STATUS_ACCEPTED,
    STATUS_ASSIGNED,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    STATUS_PENDING,
    STATUS_SUPPORT,
    MissionService,
    assigned,
    briefing_embed,
    can_act,
    command_member,
    field_lead,
    parse_briefing,
    resolve_db_path,
    sanitize_mentions,
    validate_embed,
)

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "missions.example.json").read_text())
ACTOR = 900000000000000001
FIXED = datetime(2027, 1, 3, 12, 0, 0, tzinfo=UTC)


def parsed(**over):
    values = {
        "Name": "Escort the Meridian haul",
        "Division": "Combat",
        "Subdivision": "Strike Teams",
        "Type": "Escort",
        "Priority": "High",
        "Location": "Hurston • Everus Harbor",
        "Objectives": "Keep the hauler intact.\nClear the ambush lane.",
        "Personnel": "Two fire teams and one command observer.",
        "Equipment": "Four fighters, one dropship.",
        "Time": "2027-01-10 19:30",
        "Payout": "40,000 aUEC",
        "Instructions": "Report to the control channel ten minutes early.",
    }
    values.update(over)
    return "\n".join(f"{key}: {value}" for key, value in values.items())


class Parsing(unittest.TestCase):
    def test_parses_all_twelve_canonical_fields(self):
        fields = parse_briefing(parsed())
        self.assertEqual(fields["name"], "Escort the Meridian haul")
        self.assertEqual(fields["division"], "Combat")
        self.assertEqual(fields["subdivision"], "Strike Teams")
        self.assertEqual(fields["priority"], "High")
        self.assertEqual(fields["time"], "2027-01-10 19:30 UTC")
        self.assertEqual(fields["objectives"], "Keep the hauler intact.\nClear the ambush lane.")

    def test_labels_are_case_and_spacing_tolerant(self):
        text = parsed().replace("Name:", "  name :", 1)
        self.assertEqual(parse_briefing(text)["name"], "Escort the Meridian haul")

    def test_division_and_subdivision_are_strict_and_matched(self):
        fields = parse_briefing(parsed(Division="combat", Subdivision="strike teams"))
        self.assertEqual((fields["division"], fields["subdivision"]), ("Combat", "Strike Teams"))
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Division="Combat", Subdivision="Onboard Medics"))
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Subdivision="Pizza Teams"))
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Division="Science"))

    def test_priority_is_closed_set(self):
        for value in ("low", "normal", "HIGH", "critical"):
            self.assertEqual(
                parse_briefing(parsed(Priority=value))["priority"], value.title()
            )
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Priority="Urgent"))

    def test_time_requires_utc_calendar_value(self):
        self.assertEqual(parse_briefing(parsed(Time="2027-01-10T19:30Z"))["time"], "2027-01-10 19:30 UTC")
        for value in ("soon", "2027-13-40 99:99", "2027-01-10"):
            with self.assertRaises(Refuse):
                parse_briefing(parsed(Time=value))

    def test_missing_duplicate_unknown_and_empty_fields_refused(self):
        missing = "Name: Only a name"
        with self.assertRaises(Refuse):
            parse_briefing(missing)
        dup = parsed() + "\nPriority: Low"
        with self.assertRaises(Refuse):
            parse_briefing(dup)
        unknown = parsed() + "\nNotes: extra"
        with self.assertRaises(Refuse):
            parse_briefing(unknown)
        empty = parsed().replace("Location: Hurston • Everus Harbor", "Location:  ")
        with self.assertRaises(Refuse):
            parse_briefing(empty)

    def test_requires_each_field_to_be_present(self):
        for field in ("Name", "Objectives", "Instructions"):
            lines = [line for line in parsed().splitlines() if not line.startswith(field + ":")]
            with self.assertRaises(Refuse):
                parse_briefing("\n".join(lines))

    def test_overall_and_field_length_limits_are_strict(self):
        with self.assertRaises(Refuse):
            parse_briefing(parsed() + "x" * 4000)
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Name="n" * 91))
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Objectives="o" * 901))
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Payout="p" * 121))

    def test_rejects_control_characters_and_non_string(self):
        with self.assertRaises(Refuse):
            parse_briefing(None)
        with self.assertRaises(Refuse):
            parse_briefing(parsed(Location="Hurston\x00"))

    def test_mentions_are_neutralised_in_stored_text(self):
        fields = parse_briefing(
            parsed(
                Objectives="@everyone meet @here <@123456789012345678> "
                "<@&987654321098765432> <@!111111111111111111>"
            )
        )
        body = fields["objectives"]
        for token in ("@everyone", "@here", "<@123", "<@&987", "<@!111"):
            self.assertNotIn(token, body)
        self.assertEqual(
            sanitize_mentions("@EVERYONE @here <@1> <@&2>"),
            "@\u200bEVERYONE @\u200bhere [mention removed] [mention removed]",
        )

    def test_continuation_lines_preserve_paragraphs(self):
        fields = parse_briefing(parsed(Instructions="Line one.\n\nLine two."))
        self.assertEqual(fields["instructions"], "Line one.\n\nLine two.")

    def test_multiple_divisions_and_subdivisions(self):
        fields = parse_briefing(
            parsed(
                Division="Combat, Medical",
                Subdivision="Combat/Strike Teams; Medical/Search and Rescue",
            )
        )
        self.assertEqual(fields["division"], "Combat, Medical")
        self.assertEqual(
            fields["subdivision"],
            "Combat/Strike Teams; Medical/Search and Rescue",
        )
        self.assertEqual(
            missions.route_pairs(fields["division"], fields["subdivision"]),
            [("Combat", "Strike Teams"), ("Medical", "Search and Rescue")],
        )

    def test_multiple_subdivisions_in_one_division(self):
        fields = parse_briefing(
            parsed(Division="Combat", Subdivision="Strike Teams; Armored Teams")
        )
        self.assertEqual(fields["division"], "Combat")
        self.assertEqual(fields["subdivision"], "Strike Teams; Armored Teams")
        self.assertEqual(
            missions.route_pairs(fields["division"], fields["subdivision"]),
            [("Combat", "Strike Teams"), ("Combat", "Armored Teams")],
        )

    def test_qualified_single_route_normalises_to_legacy_form(self):
        fields = parse_briefing(
            parsed(Division="Combat", Subdivision="Combat/Strike Teams")
        )
        self.assertEqual(fields["division"], "Combat")
        self.assertEqual(fields["subdivision"], "Strike Teams")

    def test_invalid_multi_route_selections_refused(self):
        cases = [
            ("Combat, Medical", "Strike Teams"),
            ("Combat, Medical", "Combat/Strike Teams"),
            ("Combat", "Medical/Search and Rescue"),
            ("Combat, Medical", "Combat/Strike Teams; Medical/Pizza Team"),
            ("Combat, Medical", "Combat/Strike Teams; Combat/Strike Teams"),
            ("Combat, Medical", "Combat/Strike Teams; Medical/Search and Rescue; Science/Lab"),
            ("Combat,", "Combat/Strike Teams"),
            ("Combat", "Strike Teams;"),
        ]
        for division, subdivision in cases:
            with self.assertRaises(Refuse, msg=(division, subdivision)):
                parse_briefing(parsed(Division=division, Subdivision=subdivision))

    def test_route_pairs_accepts_persisted_canonical_strings(self):
        self.assertEqual(
            missions.route_pairs("Combat", "Strike Teams"),
            [("Combat", "Strike Teams")],
        )
        self.assertEqual(
            missions.route_pairs(
                "Combat, Medical",
                "Combat/Strike Teams; Medical/Search and Rescue",
            ),
            [("Combat", "Strike Teams"), ("Medical", "Search and Rescue")],
        )

    def test_text_before_first_label_is_refused(self):
        with self.assertRaises(Refuse):
            parse_briefing("Please do this mission\n" + parsed())


class PolicyAndRender(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = MissionService(
            Path(self.tmp.name) / "missions.sqlite3", CONFIG, clock=lambda: FIXED
        )
        self.mission = self.service.create(parse_briefing(parsed()), ACTOR).mission
        self.route_role = CONFIG["routes"]["Combat"]["Strike Teams"]["role"]
        self.command = CONFIG["command_roles"][0]
        self.lead = CONFIG["field_lead_roles"][0]

    def tearDown(self):
        self.tmp.cleanup()

    def test_command_and_route_membership(self):
        self.assertTrue(command_member({self.command}, CONFIG))
        self.assertFalse(command_member({self.lead}, CONFIG))
        self.assertTrue(assigned({self.route_role}, CONFIG, "Combat", "Strike Teams"))
        self.assertFalse(assigned({self.route_role}, CONFIG, "Medical", "Onboard Medics"))
        self.assertTrue(
            field_lead({self.lead, self.route_role}, CONFIG, "Combat", "Strike Teams")
        )
        self.assertFalse(
            field_lead({self.lead}, CONFIG, "Combat", "Strike Teams")
        )
        self.assertFalse(
            field_lead(
                {CONFIG["field_lead_roles"][0] + 999, self.route_role},
                CONFIG,
                "Combat",
                "Strike Teams",
            )
        )

    def test_action_matrix(self):
        personnel = {self.route_role}
        leads = {self.lead, self.route_role}
        command = {self.command}
        for roles in (personnel, leads, command):
            self.assertTrue(can_act("acknowledge", roles, CONFIG, self.mission))
            self.assertTrue(can_act("accept", roles, CONFIG, self.mission))
            self.assertTrue(can_act("request_support", roles, CONFIG, self.mission))
        self.assertFalse(can_act("begin", personnel, CONFIG, self.mission))
        self.assertTrue(can_act("begin", leads, CONFIG, self.mission))
        self.assertTrue(can_act("complete", command, CONFIG, self.mission))
        self.assertTrue(can_act("fail", leads, CONFIG, self.mission))
        self.assertFalse(can_act("complete", personnel, CONFIG, self.mission))
        self.assertFalse(can_act("cancel", leads, CONFIG, self.mission))
        self.assertTrue(can_act("cancel", command, CONFIG, self.mission))
        self.assertFalse(can_act("nonsense", command, CONFIG, self.mission))

    def test_embed_is_deterministic_and_has_all_twelve_fields(self):
        first = briefing_embed(self.mission)
        second = briefing_embed(self.mission)
        self.assertEqual(first, second)
        self.assertEqual(first["title"], "NIDC-OPS-0001 • Escort the Meridian haul")
        self.assertEqual(first["footer"]["text"], "NIDC-OPS-0001 • NIDC Operations")
        self.assertEqual([f["name"] for f in first["fields"]], [LABELS[f] for f in (
            "name", "division", "subdivision", "type", "priority", "location",
            "objectives", "personnel", "equipment", "time", "payout", "instructions",
        )])
        self.assertIn(STATUS_PENDING, first["description"])
        self.assertEqual(first["color"], 0xE67E22)

    def test_embed_limits_are_strict(self):
        with self.assertRaises(Refuse):
            validate_embed({"title": "x", "fields": [{"name": "n", "value": "v" * 1025}]})
        with self.assertRaises(Refuse):
            validate_embed({"title": "x", "description": "d" * 4097})
        with self.assertRaises(Refuse):
            validate_embed(
                {"title": "x", "fields": [{"name": "n", "value": "v"} for _ in range(26)]}
            )
        with self.assertRaises(Refuse):
            validate_embed(
                {
                    "title": "x",
                    "description": "d",
                    "fields": [{"name": "n", "value": "v" * 1024} for _ in range(6)],
                }
            )

    def test_renderer_uses_sanitised_text(self):
        fields = parse_briefing(parsed(Objectives="@everyone push <@123456789012345678>"))
        mission = self.service.create(fields, ACTOR).mission
        embed = briefing_embed(mission)
        body = " ".join(f["value"] for f in embed["fields"])
        self.assertNotIn("@everyone", body)
        self.assertNotIn("<@123", body)

    def test_multi_route_mission_persists_and_authorizes_any_route(self):
        fields = parse_briefing(
            parsed(
                Division="Combat, Medical",
                Subdivision="Combat/Strike Teams; Medical/Search and Rescue",
            )
        )
        mission = self.service.create(fields, ACTOR).mission
        self.assertEqual(
            mission.routes,
            [("Combat", "Strike Teams"), ("Medical", "Search and Rescue")],
        )
        reopened = MissionService(self.service.path, CONFIG)
        self.assertEqual(
            reopened.get(mission.id).routes,
            [("Combat", "Strike Teams"), ("Medical", "Search and Rescue")],
        )
        medical_role = CONFIG["routes"]["Medical"]["Search and Rescue"]["role"]
        self.assertTrue(can_act("accept", {medical_role}, CONFIG, mission))
        self.assertTrue(can_act("request_support", {medical_role}, CONFIG, mission))
        self.assertFalse(can_act("begin", {medical_role}, CONFIG, mission))
        lead = CONFIG["field_lead_roles"][0]
        self.assertTrue(can_act("begin", {lead, medical_role}, CONFIG, mission))

    def test_same_division_multiple_routes_keep_canonical_strings(self):
        fields = parse_briefing(
            parsed(Division="Combat", Subdivision="Strike Teams; Armored Teams")
        )
        mission = self.service.create(fields, ACTOR).mission
        self.assertEqual(mission.division, "Combat")
        self.assertEqual(mission.subdivision, "Strike Teams; Armored Teams")
        self.assertEqual(
            mission.routes,
            [("Combat", "Strike Teams"), ("Combat", "Armored Teams")],
        )


class Integration(unittest.TestCase):
    def test_intents_without_missions_stay_unprivileged(self):
        import ops

        intents = ops.intents_for(None)
        self.assertTrue(intents.guilds)
        self.assertTrue(intents.dm_messages)
        self.assertFalse(intents.guild_messages)
        self.assertFalse(intents.message_content)
        self.assertFalse(intents.members)

    def test_mission_intents_need_only_guild_messages_by_default(self):
        import ops

        intents = ops.intents_for(CONFIG)
        self.assertTrue(intents.guild_messages)
        self.assertFalse(intents.message_content)
        self.assertFalse(intents.members)
        plain = ops.intents_for(dict(CONFIG, allow_plain_intake=True))
        self.assertTrue(plain.message_content)

    def test_register_commands_on_real_command_tree(self):
        import discord as d

        client = d.Client(intents=d.Intents.none())
        tree = d.app_commands.CommandTree(client)
        missions.register_commands(tree, d.Object(id=1), CONFIG)
        commands = {c.name: c for c in tree.get_commands(guild=d.Object(id=1))}
        self.assertEqual(
            set(commands),
            {"mission", "missionstatus", "missioncancel", "missionretry"},
        )
        self.assertEqual(
            [p.name for p in commands["mission"].parameters], ["briefing"]
        )
        self.assertEqual(
            [p.name for p in commands["missioncancel"].parameters],
            ["mission_id", "reason"],
        )

    def test_adapter_import_order_does_not_break_facade(self):
        import subprocess
        import sys

        code = (
            "import missions_adapters; import missions; "
            "assert callable(missions.setup); "
            "assert callable(missions.mission_view)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "missions.sqlite3"
        self.service = MissionService(self.path, CONFIG, clock=lambda: FIXED)
        self.fields = parse_briefing(parsed())

    def tearDown(self):
        self.tmp.cleanup()

    def test_allocates_durable_sequential_ids_and_fields(self):
        first = self.service.create(self.fields, ACTOR)
        second = self.service.create(self.fields, ACTOR)
        self.assertEqual(first.mission.id, "NIDC-OPS-0001")
        self.assertEqual(second.mission.id, "NIDC-OPS-0002")
        self.assertEqual(first.mission.status, STATUS_PENDING)
        self.assertEqual(first.mission.name, "Escort the Meridian haul")
        self.assertEqual(first.mission.division, "Combat")
        self.assertEqual(first.mission.actor, ACTOR)
        self.assertEqual(first.mission.created_at, FIXED.isoformat(timespec="seconds"))
        reopened = MissionService(self.path, CONFIG)
        self.assertEqual(reopened.get("NIDC-OPS-0001").name, first.mission.name)

    def test_id_lookup_is_case_insensitive_and_missing_refused(self):
        self.service.create(self.fields, ACTOR)
        self.assertEqual(self.service.get("nidc-ops-0001").id, "NIDC-OPS-0001")
        with self.assertRaises(Refuse):
            self.service.get("NIDC-OPS-9999")
        with self.assertRaises(Refuse):
            self.service.get("nope")

    def test_full_status_flow_and_audit_actor_time(self):
        mission = self.service.create(self.fields, ACTOR).mission
        path = [
            ("acknowledge", STATUS_ASSIGNED),
            ("accept", STATUS_ACCEPTED),
            ("begin", STATUS_IN_PROGRESS),
            ("request_support", STATUS_SUPPORT),
            ("complete", STATUS_COMPLETED),
        ]
        for action, expected in path:
            change = self.service.transition(
                mission.id, action, ACTOR, report="Status report."
            )
            self.assertEqual(change.mission.status, expected)
            self.assertTrue(change.changed)
        events = self.service.events(mission.id)
        self.assertEqual([e.action for e in events], ["Created"] + [a for a, _ in path])
        self.assertEqual(events[0].actor, ACTOR)
        self.assertEqual(events[0].at, FIXED.isoformat(timespec="seconds"))
        self.assertIn("Status report.", events[-1].detail)
        with self.assertRaises(Refuse):
            self.service.transition(mission.id, "fail", ACTOR, report="late")

    def test_fail_and_cancel_paths(self):
        fail = self.service.create(self.fields, ACTOR).mission
        self.service.transition(fail.id, "acknowledge", ACTOR)
        self.assertEqual(
            self.service.transition(fail.id, "fail", ACTOR, report="Losses.").mission.status,
            STATUS_FAILED,
        )
        cancel = self.service.create(self.fields, ACTOR).mission
        self.assertEqual(
            self.service.transition(
                cancel.id, "cancel", ACTOR, report="Command withdrew it."
            ).mission.status,
            STATUS_CANCELLED,
        )
        for action in ("accept", "begin", "complete"):
            with self.assertRaises(Refuse):
                self.service.transition(cancel.id, action, ACTOR, report="x")

    def test_invalid_transitions_and_actions_refused(self):
        mission = self.service.create(self.fields, ACTOR).mission
        for action in ("begin", "complete", "request_support"):
            with self.assertRaises(Refuse):
                self.service.transition(mission.id, action, ACTOR, report="x")
        with self.assertRaises(Refuse):
            self.service.transition(mission.id, "teleport", ACTOR)
        for action in ("complete", "request_support", "fail"):
            with self.assertRaises(Refuse):
                self.service.transition(
                    self.service.create(self.fields, ACTOR).mission.id,
                    action,
                    ACTOR,
                    report="",
                )

    def test_concurrent_creation_never_duplicates_ids(self):
        ids = []
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                value = self.service.create(self.fields, ACTOR).mission.id
                with lock:
                    ids.append(value)
            except Exception as error:  # noqa: BLE001 - collect thread failures
                with lock:
                    errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(ids)), 20)
        self.assertEqual(sorted(ids), [f"NIDC-OPS-{n:04d}" for n in range(1, 21)])

    def test_concurrent_transition_has_one_winner(self):
        mission = self.service.create(self.fields, ACTOR).mission
        self.service.transition(mission.id, "acknowledge", ACTOR)
        self.service.transition(mission.id, "accept", ACTOR)
        results = []

        def worker():
            try:
                results.append(self.service.transition(mission.id, "begin", ACTOR).changed)
            except Refuse:
                results.append(False)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.service.get(mission.id).status, STATUS_IN_PROGRESS)

    def test_acknowledge_persists_actor_and_accept_reassigns(self):
        mission = self.service.create(self.fields, ACTOR).mission
        ack = self.service.transition(mission.id, "acknowledge", 700000000000000001)
        self.assertEqual(ack.mission.assignee, 700000000000000001)
        accept = self.service.transition(mission.id, "accept", 700000000000000002)
        self.assertEqual(accept.mission.assignee, 700000000000000002)

    def test_direct_create_rejects_control_and_overlong_fields(self):
        fields = dict(self.fields)
        fields["objectives"] = "bad\x00value"
        with self.assertRaises(Refuse):
            self.service.create(fields, ACTOR)
        fields = dict(self.fields)
        fields["instructions"] = "x" * (LIMITS["instructions"] + 1)
        with self.assertRaises(Refuse):
            self.service.create(fields, ACTOR)

    def test_report_is_sanitised_before_length_check(self):
        mission = self.service.create(self.fields, ACTOR).mission
        self.service.transition(mission.id, "acknowledge", ACTOR)
        self.service.transition(mission.id, "accept", ACTOR)
        self.service.transition(mission.id, "begin", ACTOR)
        with self.assertRaises(Refuse):
            self.service.transition(mission.id, "complete", ACTOR, "@here" * 180)

    def test_old_audit_table_is_migrated_to_event_channel_key(self):
        import sqlite3

        path = Path(self.tmp.name) / "old.sqlite3"
        conn = sqlite3.connect(path)
        conn.executescript(
            "CREATE TABLE audit_outbox (event_id INTEGER PRIMARY KEY, channel_id INTEGER, "
            "message_id INTEGER, state TEXT, attempts INTEGER, last_error TEXT);"
            "INSERT INTO audit_outbox VALUES (77, 88, 99, 'sent', 1, '');"
        )
        conn.commit()
        conn.close()
        service = MissionService(path, CONFIG)
        row = service.audit_row(77, 88)
        self.assertIsNotNone(row)
        self.assertEqual(row["state"], "sent")
        self.assertEqual(row["message_id"], 99)

    def test_database_path_must_live_outside_source(self):
        with self.assertRaises(Refuse):
            resolve_db_path(ROOT / "missions.sqlite3", root=ROOT)
        outside = resolve_db_path(self.path, root=ROOT)
        self.assertEqual(outside, self.path)

    def test_database_and_new_parent_permissions(self):
        import stat

        parent = Path(self.tmp.name) / "new" / "nested"
        path = parent / "missions.sqlite3"
        MissionService(path, CONFIG)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
