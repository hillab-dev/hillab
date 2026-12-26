"""Chat notifications through incoming webhooks: Slack, Matrix (a hookshot generic webhook),
Zulip (its Slack-compatible ``slack_incoming`` integration) and ntfy (phone push).

Messages are written once in Markdown-ish form with ``[text](url)`` links; each kind gets its
own markup.

A notifier is a class registered in the ``hillab.notifiers`` entry-point group under its
``kind`` (the built-in four too), so a plug-in package can add one::

    [project.entry-points."hillab.notifiers"]
    teams = "acme_hillab.teams:Teams"

It does what :class:`Notifier` says. A room's ``options:`` in ``config.yaml`` is for its own
settings.
"""

from __future__ import annotations

import html
import re
from typing import Any, ClassVar, Protocol
from urllib.parse import urlsplit

from hillab.home import NOTIFIERS, NotifyConfig, resolve_secret
from hillab.util.http import Http, call, http_within
from hillab.util.registry import Registry

LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
CODE = re.compile(r"`([^`]+)`")
BOLD = re.compile(r"\*\*([^*]+)\*\*")


def to_slack(text: str) -> str:
    """Slack mrkdwn: ``<url|text>`` links, ``*bold*``."""
    out = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out = LINK.sub(lambda m: f"<{m.group(2)}|{m.group(1)}>", out)
    return BOLD.sub(r"*\1*", out)


def to_html(text: str) -> str:
    out = html.escape(text, quote=False)
    out = LINK.sub(lambda m: f'<a href="{html.escape(m.group(2))}">{m.group(1)}</a>', out)
    out = CODE.sub(r"<code>\1</code>", out)
    out = BOLD.sub(r"<b>\1</b>", out)
    return out.replace("\n", "<br>")


# ntfy: per event, (tags shown as emoji, priority 1-5)
NTFY_STYLE = {
    "main_failed": (["rotating_light"], 4),
    "main_fixed": (["white_check_mark"], 3),
    "run_passed": (["white_check_mark"], 2),
    "run_failed": (["x"], 3),
    "run_incomplete": (["construction"], 3),
    "run_error": (["warning"], 3),
    "quarantined": (["wrench"], 4),
    "suspect": (["mag"], 3),
    "drained": (["no_entry"], 2),
    "equipment_quarantined": (["electric_plug"], 4),
}


def plain(text: str) -> str:
    return BOLD.sub(r"\1", CODE.sub(r"\1", LINK.sub(r"\1", text)))


def ntfy_payload(topic: str, text: str, event: str | None) -> dict[str, Any]:
    """ntfy's JSON publish: the first line is the title, the rest the (Markdown) message; the
    first link is what tapping the notification opens."""
    first, _, rest = text.partition("\n")
    tags, priority = NTFY_STYLE.get(event or "", ([], 3))
    body: dict[str, Any] = {
        "topic": topic,
        "title": plain(first),
        "message": rest or plain(first),
        "markdown": True,
        "tags": tags,
        "priority": priority,
    }
    link = LINK.search(text)
    if link:
        body["click"] = link.group(2)
    return body


def payload(kind: str, text: str) -> dict[str, str]:
    """The webhook body for a Slack-style room, or a Matrix one (hookshot: ``text`` is the
    plain body, ``html`` the formatted one)."""
    if kind == "matrix":
        return {"text": LINK.sub(r"\1 (\2)", text), "html": to_html(text)}
    return {"text": to_slack(text)}  # slack, and zulip's slack_incoming endpoint


class Notifier(Protocol):
    """One chat service. ``send`` posts ``text`` (Markdown-ish, see above) to ``target``;
    ``url`` is already resolved (``env:NAME`` read). ``event`` is one of
    :data:`hillab.home.NotifyEvent`, or None for a message that isn't one. An exception is
    logged as the room's error."""

    kind: ClassVar[str]

    def send(
        self, target: NotifyConfig, url: str, text: str, http: Http, event: str | None
    ) -> None: ...


class Slack:
    """A Slack incoming webhook; Zulip and Matrix (hookshot) differ only in the payload."""

    kind = "slack"

    def send(
        self, target: NotifyConfig, url: str, text: str, http: Http, event: str | None
    ) -> None:
        call(http, "POST", url, {}, payload(self.kind, text))


class Zulip(Slack):
    kind = "zulip"


class Matrix(Slack):
    kind = "matrix"


class Ntfy:
    kind = "ntfy"

    def send(
        self, target: NotifyConfig, url: str, text: str, http: Http, event: str | None
    ) -> None:
        parts = urlsplit(url)  # the topic's URL: https://ntfy.example/<topic>
        topic = parts.path.strip("/")
        if not topic or "/" in topic:
            raise ValueError(f"notify (ntfy): {parts.scheme}://{parts.netloc}/<topic> expected")
        headers = {}
        token = resolve_secret(target.token)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        root = f"{parts.scheme}://{parts.netloc}/"
        call(http, "POST", root, headers, ntfy_payload(topic, text, event))


notifiers: Registry[type[Notifier]] = Registry.of(NOTIFIERS)


def send(
    target: NotifyConfig, text: str, http: Http | None = None, event: str | None = None
) -> None:
    url = resolve_secret(target.url)
    if not url:
        raise ValueError(
            f"notify ({target.kind}): url is not set (or its environment variable is empty)"
        )
    notifier = notifiers.require(target.kind)()
    notifier.send(target, url, text, http or http_within(target.timeout), event)
