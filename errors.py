"""Shared refusal error used by the bot and the mission extension."""


class Refuse(Exception):
    """A user-facing, safe refusal. The message is shown verbatim."""
