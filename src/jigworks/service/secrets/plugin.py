"""Secrets as a plug-in (decision 0020): where values come from and who may have them.

Counted as configured whenever it is installed: a project's secrets can be in the home's store
(``jigworks secret set``) as well as in ``config.yaml``'s ``secrets:``.
"""

from __future__ import annotations

from typing import Any


class SecretsPlugin:
    name = "secrets"

    def configured(self, config: Any) -> bool:
        return True

    def secrets_broker(self, config: Any, home: Any) -> Any:
        from jigworks.service.secrets import Broker

        return Broker(config, home)

    def config_errors(self, config: Any) -> list[str]:
        from jigworks.service.secrets import validate_config

        return validate_config(config)

    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
        from jigworks.service.secrets.routes import router

        return [router(daemon, need, tcp=tcp)]

    def commands(self, app: Any) -> None:
        from jigworks.service.secrets.cli import secret_app

        app.add_typer(secret_app, name="secret")


plugin = SecretsPlugin()
