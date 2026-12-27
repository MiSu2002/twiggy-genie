from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.state import (
    OrderRequest,
    PreviewRequest,
    create_preview_internal,
    get_current_user,
    get_optional_user,
    orders,
    place_order_internal,
    refresh_order,
    save_snapshot,
    state_lock,
)

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("/preview")
def preview_order_endpoint(
    req: PreviewRequest,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    owner_id = user["id"] if user else None
    return create_preview_internal(req.session_id, owner_id=owner_id, budget=req.budget)


@router.post("")
def place_order_endpoint(
    req: OrderRequest,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    owner_id = user["id"] if user else None
    return place_order_internal(req, owner_id=owner_id)


@router.get("/{order_id}")
def track_order_endpoint(
    order_id: str,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    with state_lock:
        order = orders.get(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        if user and order.get("owner_id") not in (None, user["id"]):
            raise HTTPException(status_code=403, detail="Forbidden")
        return dict(refresh_order(order))


@router.post("/{order_id}/cancel")
def cancel_order_endpoint(
    order_id: str,
    user: dict[str, Any] | None = Depends(get_optional_user),
):
    with state_lock:
        order = orders.get(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        if user and order.get("owner_id") not in (None, user["id"]):
            raise HTTPException(status_code=403, detail="Forbidden")
        current = refresh_order(order)
        if current["status"] in {"OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"}:
            raise HTTPException(status_code=409, detail=f"Cannot cancel order in status {current['status']}")
        order["cancelled"] = True
        order["status"] = "CANCELLED"
        save_snapshot()
        return dict(order)


@router.post("/{order_id}/sim-tick")
def tick_order_endpoint(
    order_id: str,
    seconds: float = Query(default=15.0, gt=0, le=3600),
    user=Depends(get_current_user),
):
    with state_lock:
        order = orders.get(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        if order.get("owner_id") not in (None, user["id"]):
            raise HTTPException(status_code=403, detail="Forbidden")
        if not order.get("cancelled") and order.get("status") != "DELIVERED":
            order["sim_elapsed_seconds"] = float(order.get("sim_elapsed_seconds") or 0) + seconds
            refresh_order(order)
            save_snapshot()
        return dict(order)