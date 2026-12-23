"""Shared failures exposed by the benchmark engines and queue."""


class Conflict(Exception):
    """The engine slot is taken. The queue can retry later."""


class NotFound(Exception):
    """Unknown queue entry or model."""


class BadInput(Exception):
    """Invalid input that retrying cannot fix."""
