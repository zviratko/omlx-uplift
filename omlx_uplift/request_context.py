"""Request-local labels for the admin inspector. Never inspect HTTP bodies or headers."""
from __future__ import annotations

import functools
import ipaddress
import logging
from contextvars import ContextVar

log = logging.getLogger(__name__)
_context = ContextVar("uplift_inference", default=None)
_PATHS = {"/v1/chat/completions", "/v1/completions", "/v1/responses", "/v1/messages"}


class InferenceContext:
    """Carry the ASGI peer across streaming tasks without wrapping receive/send."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope.get("type") != "http" or scope.get("method") != "POST"
                or scope.get("path") not in _PATHS):
            return await self.app(scope, receive, send)
        labels = {}
        peer = scope.get("client")
        if peer:
            try:
                labels["client_ip"] = str(ipaddress.ip_address(peer[0]))
            except (IndexError, TypeError, ValueError):
                pass
        token = _context.set(labels)
        try:
            return await self.app(scope, receive, send)
        finally:
            # Tasks that outlive the HTTP request must not inherit its labels.
            labels.clear()
            _context.reset(token)


def observe_model(server):
    """Observe the HTTP layer's existing attribution, never invoke model resolution.

    Only a configured alias of the actual serving model qualifies. A fallback
    or a profile name is not an alias. Older servers still get the peer IP.
    """
    original = getattr(server, "_serving_model_id", None)
    if not callable(original) or getattr(original, "_uplift_hook", False):
        return

    @functools.wraps(original)
    def observed(*args, **kwargs):
        served = original(*args, **kwargs)
        labels = _context.get()
        if labels is not None:
            try:
                requested = args[1] if len(args) > 1 else kwargs.get("requested_model")
                labels.pop("alias", None)
                if served and isinstance(requested, str) and requested and requested != served:
                    manager = server._server_state.settings_manager
                    if manager.get_model_id_for_alias(requested) == served:
                        labels["alias"] = (served, requested)
            except Exception:
                log.debug("model alias unavailable", exc_info=True)
        return served

    observed._uplift_hook = True
    server._serving_model_id = observed


def current(model):
    labels = _context.get()
    if not labels:
        return {}
    out = {}
    if labels.get("client_ip"):
        out["client_ip"] = labels["client_ip"]
    alias = labels.get("alias")
    if alias and alias[0] == model:
        out["model_alias"] = alias[1]
    return out
