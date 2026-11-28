"""Per-user data isolation helpers.

There is exactly one user in the local demo, but every query in the API layer is
scoped by user_id anyway. Retrofitting tenancy later is how cross-user leaks
happen.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status


def assert_owner(obj: Any | None, user_id: str, *, what: str = "record") -> Any:
    if obj is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")
    owner = getattr(obj, "user_id", None)
    if owner is not None and owner != user_id:
        # Do not reveal that the record exists for another tenant.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")
    return obj


def scoped(query, model, user_id: str):
    return query.filter(model.user_id == user_id)
