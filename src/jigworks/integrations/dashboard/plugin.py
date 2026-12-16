"""The ``dashboard`` plug-in (decision 0023): active whenever installed, unless
``dashboard: {enabled: false}``."""

from __future__ import annotations

from typing import Any


class DashboardPlugin:
    name = "dashboard"

    def configured(self, config: Any) -> bool:
        dash = getattr(config, "dashboard", None)
        return dash is None or bool(dash.enabled)

    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
        if not tcp:  # a browser reaches the coordinator over TCP only
            return []
        from jigworks.integrations.dashboard.routes import router

        return [router(daemon)]


plugin = DashboardPlugin()
