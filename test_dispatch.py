import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import ops


class Dispatch(unittest.IsolatedAsyncioTestCase):
    async def test_receipts(self):
        who = NS(send=AsyncMock(), bot=False)
        self.assertTrue(hasattr(ops.dispatch, "receipt"))
        self.assertTrue(await ops.dispatch.receipt(who, 7, 9, "report", False))
        body = who.send.await_args.args[0]
        self.assertIn("/7/9", body)
        self.assertNotIn("report", body)
        await ops.dispatch.receipt(who, 7, 9, "contract", True)
        self.assertNotIn("/7/9", who.send.await_args.args[0])
        who.send.side_effect = TimeoutError
        self.assertFalse(await ops.dispatch.receipt(who, 7, 9, "apply", False))
        who.send.side_effect = None
        self.assertTrue(await ops.dispatch.receipt(who, 7, 9, "certify", False))
        self.assertIn("certification", who.send.await_args.args[0])

    async def test_status(self):
        who = NS(send=AsyncMock(), bot=False)
        self.assertTrue(await ops.dispatch.status(who, 7, 9, "application"))
        body = who.send.await_args.args[0]
        self.assertIn("/7/9", body)
        self.assertIn("status changed", body)
        self.assertNotIn("accept", body.casefold())
        self.assertNotIn("recruit", body.casefold())
        who.send.side_effect = TimeoutError
        self.assertFalse(await ops.dispatch.status(who, 7, 9, "application"))
        bot = NS(send=AsyncMock(), bot=True)
        self.assertFalse(await ops.dispatch.status(bot, 7, 9, "application"))
        bot.send.assert_not_awaited()

    async def test_route(self):
        self.assertTrue(ops.client.intents.dm_messages)
        self.assertFalse(ops.client.intents.message_content)
        self.assertIn("DM", ops.client.activity.name)
        g = NS(id=ops.G, fetch_member=AsyncMock(return_value=NS(id=7)))
        desk = NS(
            name="recruitment-desk",
            id=11,
            permissions_for=lambda m: NS(
                view_channel=True, use_application_commands=True
            ),
        )
        g.text_channels = [desk]
        m = NS(
            guild=None,
            author=NS(id=7, bot=False),
            channel=NS(send=AsyncMock()),
            content="apply private example",
        )
        await ops.dispatch.route(m, g)
        text = m.channel.send.await_args.args[0]
        self.assertIn("/apply", text)
        self.assertIn(f"/{ops.G}/11", text)
        self.assertNotIn("private example", text)
        await ops.dispatch.route(m, g)
        m.channel.send.assert_awaited_once()
        m.guild = g
        m.author.id = 9
        await ops.dispatch.route(m, g)
        m.channel.send.assert_awaited_once()
        desk.permissions_for = lambda m: NS(view_channel=False)
        self.assertNotIn("/11", ops.dispatch.guide(g, None, "apply"))