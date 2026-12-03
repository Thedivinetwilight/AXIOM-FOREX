"""Page dispatch: one registry, one renderer, and nothing implicit.

``PAGES`` is the whole of the served surface: every route in ``app.GET_ROUTES``
has exactly one entry here, and there is no second map or alternate template beside
it. An unknown page key receives a dedicated unavailable-route document rather
than borrowing any workstation page as a fallback.
"""

from __future__ import annotations

from typing import Any, Callable

from html import escape

from ..context import PageContext
from . import shell
from .components import button_link, notice, page_head
from .pages import (
    account,
    autopilot,
    data,
    kronos,
    live,
    mode,
    monitoring,
    overview,
    provider_setup,
    quick_setup,
    setup,
    start,
    strategies,
)
from .theme import STYLES  # re-exported for the tests that read it

PAGES: dict[str, Callable[[PageContext], str]] = {
    "health": monitoring.render_health,
    "activity": monitoring.render_activity,
    "positions": monitoring.render_positions,
    "performance": monitoring.render_performance,
    "autopilot": autopilot.render_autopilot,
    "live": live.render_live,
    "mode": mode.render_mode,
    "setup": setup.render_setup,
    "overview": overview.render_overview,
    "start": start.render_start,
    "account": account.render_account,
    "data": data.render_data,
    "strategies": strategies.render_strategies,
    "kronos": kronos.render_kronos,
    "quick-setup": quick_setup.render_quick_setup,
    "provider-setup": provider_setup.render_provider_setup,
}

#: Every served route has one workstation renderer.  There is no alternate
#: document, fallback template, or parallel page surface.
_REDESIGNED = frozenset(PAGES)


def render_page(ctx: PageContext) -> str:
    page = str(getattr(ctx, "page", ""))
    renderer = PAGES.get(page)
    if renderer is None:
        body = (
            page_head("Workstation", "Route unavailable", "This route is not part of the local workstation.")
            + notice("Route unavailable", "Use the command navigation to return to a served workstation screen.", tone="warn")
            + "<div class='actions'>" + button_link("/autopilot", "Open command center", tone="primary") + "</div>"
        )
        return shell.document(ctx, body)
    return shell.document(ctx, renderer(ctx))


def render_connecting(ctx: PageContext) -> str:
    """A status region while the launcher waits for the terminal to answer.

    It says what is happening, what happens if nothing answers, and that nothing
    retries on its own -- there is no timer, no polling and no meta refresh here.
    """

    head = page_head("Workstation", "Connecting to the terminal…", "")
    body = (
        head
        + "<div class='notice notice--info' role='status'>"
        "<span class='spinner' aria-hidden='true'></span>"
        "<div><strong>Connecting to MetaTrader 5…</strong>"
        "<p>Waiting for the terminal to answer. If the terminal is closed the attempt will "
        "fail and nothing will retry on its own.</p></div></div>"
        + "<p class='small muted' style='margin-top:12px'>This page does not refresh itself. "
        "<a href='/'>Back to the guided start</a></p>"
    )
    return shell.document(ctx, body)


def render_message(
    ctx: PageContext,
    *,
    tone: str,
    title: str,
    message: str,
    actions: str = "",
) -> str:
    """A standalone answer for a route that cannot render a page."""

    mapped = {"error": "danger", "danger": "danger", "warn": "warn"}.get(tone, "info")
    head = page_head("Workstation", title, "")
    body = (
        head
        + notice(title, escape(message), tone=mapped, role="alert")
        + (
            f"<div class='actions' style='margin-top:16px'>{actions}</div>"
            if actions
            else "<div class='actions' style='margin-top:16px'>"
            + button_link("/autopilot", "Back to Autopilot")
            + "</div>"
        )
    )
    return shell.document(ctx, body)


__all__ = ["PAGES", "STYLES", "render_message", "render_page", "render_connecting"]
