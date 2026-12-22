import unittest

from ops import (
    CERT,
    EC,
    GRANTABLE,
    IC,
    PINGS,
    G,
    R,
    Refuse,
    can_cert,
    cert_options,
    client,
    d,
    next_rank,
    scope,
    staff,
    ticket_acl,
    tree,
    utc,
)


class Policy(unittest.TestCase):
    def test_boundaries(self):
        self.assertFalse(can_cert({R[6]}))
        self.assertTrue(can_cert({R[7]}))
        self.assertTrue(can_cert({EC}))
        self.assertEqual(next_rank({R[7]}, {R[5]}), R[6])
        for actor, target in [
            ({R[6]}, {R[2]}),
            ({R[10]}, {R[6]}),
            ({R[7]}, {R[3], R[4]}),
            ({R[7]}, set()),
        ]:
            with self.assertRaises(Refuse):
                next_rank(actor, target)

    def test_commands(self):
        names = {c.name for c in tree.get_commands(guild=scope)}
        self.assertEqual(
            names,
            {
                "apply",
                "contract",
                "report",
                "close",
                "promote",
                "certify",
                "roster",
                "operation",
                "loa",
                "aar",
                "notifications",
                "claim",
                "release",
                "accept",
                "decline",
                "transcript",
                "requestcert",
                "schedule",
            },
        )
        self.assertFalse(tree.get_commands())
        self.assertEqual(len(CERT), 41)
        self.assertTrue(set(PINGS.values()).isdisjoint(CERT))
        self.assertNotIn(EC, GRANTABLE)

    def test_private(self):
        self.assertNotIn(R[7], staff("report"))
        self.assertIn(R[7], staff("contract"))
        self.assertNotIn(R[6], staff("apply"))
        self.assertNotIn(R[1], staff("report"))
        self.assertIn(IC, staff("certify"))
        self.assertIn(EC, staff("certify"))
        self.assertIn(R[7], staff("certify"))
        self.assertNotIn(IC, staff("apply"))
        self.assertFalse(can_cert({IC}))
        self.assertFalse(client.intents.message_content)
        self.assertFalse(client.intents.members)


class Interactions(unittest.IsolatedAsyncioTestCase):
    async def test_autocomplete(self):
        from unittest.mock import AsyncMock, Mock

        i = Mock(
            guild_id=G,
            user=Mock(spec=d.Member),
            type=d.InteractionType.autocomplete,
            response=AsyncMock(),
        )
        self.assertTrue(await tree.interaction_check(i))
        i.response.defer.assert_not_awaited()
        i.guild_id = G + 1
        self.assertFalse(await tree.interaction_check(i))

    async def test_choices(self):
        self.assertEqual([x.value for x in await cert_options(None, "(BCT)")], ["BCT"])
        self.assertEqual(await cert_options(None, "(EC)"), [])

    def test_time(self):
        for s in ["bad", "2000-01-01 00:00"]:
            with self.assertRaises(Refuse):
                utc(s)

    def test_config(self):
        for c in tree.get_commands(guild=scope):
            self.assertEqual(c.to_dict(tree)["name"], c.name)
        self.assertEqual(len(set(CERT) & set(R.values())), 0)

    def test_overwrites(self):
        from unittest.mock import Mock

        g = Mock()
        g.get_role.side_effect = lambda rid: d.Object(id=rid)
        user = d.Object(id=42)
        a = ticket_acl(g, user, "report")
        self.assertFalse(a[g.default_role].view_channel)
        self.assertTrue(a[user].view_channel)
        self.assertNotIn(d.Object(id=R[7]), a)


if __name__ == "__main__":
    unittest.main()
