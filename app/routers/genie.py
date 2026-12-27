from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.genie_agent import GenieAgent
from app.routers.orders import cancel_order_endpoint, track_order_endpoint
from app.state import (
    CartAddRequest,
    OrderRequest,
    add_to_cart_internal,
    carts,
    create_preview_internal,
    get_current_user,
    place_order_internal,
    save_snapshot,
    state_lock,
    store,
)
from app.store import normalize_allergens

router = APIRouter(prefix="/api/genie", tags=["genie"])


class AgentTurnRequest(BaseModel):
    message: str


def _agent_add_dish(user: dict[str, Any], dish_id: str, qty: int) -> dict[str, Any]:
    return add_to_cart_internal(
        CartAddRequest(
            session_id=user["id"],
            dish_id=dish_id,
            qty=qty,
            diet=user.get("diet"),
            blocked_allergens=normalize_allergens(user.get("allergens")),
        ),
        user=user,
    )


def _agent_set_qty(user_id: str, dish_id: str, qty: int) -> dict[str, Any]:
    with state_lock:
        cart = carts.setdefault(user_id, [])
        for item in cart:
            if item["dish_id"] == dish_id:
                item["qty"] = max(1, int(qty))
                break
        save_snapshot()
        return {"session_id": user_id, "items": list(cart)}


def _agent_remove_dish(user_id: str, dish_id: str) -> dict[str, Any]:
    with state_lock:
        carts[user_id] = [i for i in carts.get(user_id, []) if i["dish_id"] != dish_id]
        save_snapshot()
        return {"session_id": user_id, "items": list(carts[user_id])}


def _agent_place_order(
    user: dict[str, Any],
    confirmation_id: str,
    confirmed: bool = True,
    high_value_ack: bool = False,
) -> dict[str, Any]:
    return place_order_internal(
        OrderRequest(
            session_id=user["id"],
            confirmation_id=confirmation_id,
            confirmed=confirmed,
            high_value_ack=high_value_ack,
            budget=user.get("budget"),
        ),
        owner_id=user["id"],
    )


def _agent_track_order(user_id: str, order_id: str) -> dict[str, Any]:
    try:
        return track_order_endpoint(order_id, user={"id": user_id})
    except HTTPException as exc:
        return {"error": exc.status_code, "detail": exc.detail}


def _agent_cancel_order(user_id: str, order_id: str) -> dict[str, Any]:
    try:
        return cancel_order_endpoint(order_id, user={"id": user_id})
    except HTTPException as exc:
        return {"error": exc.status_code, "detail": exc.detail}


genie_agent = GenieAgent(
    store=store,
    get_cart_items=lambda uid: list(carts.get(uid, [])),
    add_dish=_agent_add_dish,
    set_dish_qty=_agent_set_qty,
    remove_dish=_agent_remove_dish,
    create_preview=lambda user: create_preview_internal(user["id"], user["id"], user.get("budget")),
    place_order_fn=_agent_place_order,
    track_order_fn=_agent_track_order,
    cancel_order_fn=_agent_cancel_order,
)


@router.post("/turn")
def genie_turn(req: AgentTurnRequest, user: dict[str, Any] = Depends(get_current_user)):
    return genie_agent.handle_turn(user, req.message)


@router.post("/reset")
def reset_genie_session(user: dict[str, Any] = Depends(get_current_user)):
    genie_agent.sessions.pop(user["id"], None)
    return {"status": "reset", "user_id": user["id"]}