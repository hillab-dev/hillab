"""Every audit event kind, and whether it's required (decision 0016, section 6.1).

Required events fail closed: if one can't be written, the action isn't taken. The class comes
from here, never from the caller.
"""

from __future__ import annotations

from typing import Literal

Class = Literal["required", "best_effort"]

KINDS: dict[str, Class] = {
    "run.approved": "required",
    "run.overridden": "required",
    "run.cancelled": "required",  # decision 0023
    "station.drained": "required",
    "station.returned": "required",
    "station.forgotten": "required",
    "equipment.drained": "required",  # decision 0039
    "equipment.returned": "required",
    "token.created": "required",
    "token.revoked": "required",
    "auth.session_revoked": "required",
    # decision 0043: a grant that can't be recorded isn't made; taking access away goes ahead
    "access.granted": "required",
    "access.removed": "required",
    "access.suspended": "required",
    "access.restored": "required",
    "access.imported": "required",
    "access.applied": "required",
    "invite.created": "required",
    "invite.cancelled": "required",
    "invite.accepted": "required",
    "secret.set": "required",
    "secret.removed": "required",
    "secret.delivered": "required",
    "agent.adopted": "required",
    "agent.disowned": "required",
    "home.restored": "required",  # decision 0017, section 3.8
    "lease.granted": "best_effort",
    "lease.released": "best_effort",
    "lease.used": "best_effort",
    "run.submitted": "best_effort",
    "run.untrusted_refused": "best_effort",
    "station.added": "best_effort",
    "station.quarantined": "best_effort",
    "station.requalified": "best_effort",
    "equipment.quarantined": "best_effort",
    "equipment.requalified": "best_effort",
    "auth.login": "best_effort",
    "auth.logout": "best_effort",
    "auth.login_failed": "best_effort",
    "auth.device_approved": "best_effort",
    "auth.pin_mismatch": "best_effort",
    "report.cookie_issued": "best_effort",
    "secret.refused": "best_effort",
    "secret.redacted": "best_effort",
    "config.changed": "best_effort",
    "audit.started": "best_effort",
    "audit.pruned": "best_effort",
    "audit.suppressed": "best_effort",
    "audit.chain_broken": "best_effort",
}

# Detail keys that would carry a secret: refused (decision 0016, section 6.1)
FORBIDDEN_KEYS = frozenset(
    {"secret", "value", "token", "password", "session", "cookie", "authorization"}
)
