"""Global control state (kill switch).

The kill switch is durable: it lives on the user's policy record as well as the
process settings, so a restart cannot quietly re-enable autonomous execution.
Only an explicit user action clears it.
"""

from __future__ import annotations

from app.core.config.settings import settings
from app.db.models import User

KILL_SWITCH_KEY = "kill_switch"


def kill_switch_active(user: User | None) -> bool:
    if settings.kill_switch:
        return True
    if user is None:
        return False
    return bool((user.policies or {}).get(KILL_SWITCH_KEY, False))


def set_kill_switch(user: User, active: bool) -> None:
    policies = dict(user.policies or {})
    policies[KILL_SWITCH_KEY] = bool(active)
    user.policies = policies
    settings.kill_switch = bool(active)
