from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.state import (
    CartAddRequest,
    add_to_cart_internal,
    cart_total,
    carts,
    get_optional_user,
    state_lock,
)

router = APIRouter(prefix="/cart", tags=["cart"])


def _assert_session_owner(
    session_id: str | None,
    user: dict[str, Any] | None,
    *,
    require_when_anon: bool = False,
) -> None:
    normalized = session_id.strip() if isinstance(session_id, str) else ""

    if user is None:
        if require_when_anon and not normalized:
            raise HTTPException(status_code=400, detail="session_id is required")
        return

    owner_id = user.get("id")
    if not owner_id:
        raise HTTPException(status_code=401, detail="Invalid authenticated user")

    if session_id is not None and normalized != owner_id:
        raise HTTPException(
            status_code=403,
            detail="session_id does not match authenticated user",
        )


@router.post("/add")
def add_to_cart_endpoint(
    req: CartAddRequest,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    _assert_session_owner(req.session_id, user, require_when_anon=True)
    return add_to_cart_internal(req, user=user)


@router.post("/items")
def add_cart_item_endpoint(
    req: CartAddRequest,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    _assert_session_owner(req.session_id, user, require_when_anon=True)
    return add_to_cart_internal(req, user=user)


@router.get("/{session_id}")
def get_cart_endpoint(
    session_id: str,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    _assert_session_owner(session_id, user)
    with state_lock:
        items = list(carts.get(session_id, []))
        return {
            "session_id": session_id,
            "items": items,
            "total": cart_total(session_id),
        }