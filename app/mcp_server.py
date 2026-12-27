from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Context
from pydantic import BaseModel, Field

from app.rules import dish_matches_constraints
from app.store import normalize_allergens

try:
    from app.rules import CommerceEngine  # type: ignore
except Exception:  # pragma: no cover
    CommerceEngine = Any  # type: ignore


# --- Typed Input Schemas ---
class SearchRestaurantsInput(BaseModel):
    city: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    max_price: float | None = None
    min_rating: float | None = None
    open_only: bool = True
    limit: int = Field(default=10, ge=1, le=100)


class SearchDishesInput(BaseModel):
    city: str | None = None
    query: str = ""
    cuisine: str | None = None
    veg_only: bool = False
    open_only: bool = True
    limit: int = Field(default=10, ge=1, le=25)


class GetMenuInput(BaseModel):
    restaurant_id: str = Field(min_length=1)


class AddToCartInput(BaseModel):
    dish_id: str = Field(min_length=1)
    qty: int = Field(default=1, ge=1, le=50)


class ViewCartInput(BaseModel):
    pass


class PreviewOrderInput(BaseModel):
    pass


class PlaceOrderInput(BaseModel):
    confirmation_id: str = Field(min_length=1)
    confirmed: bool = False
    high_value_ack: bool = False


class TrackOrderInput(BaseModel):
    order_id: str = Field(min_length=1)


class CancelOrderInput(BaseModel):
    order_id: str = Field(min_length=1)


# --- Typed Output Schemas ---
class ToolError(BaseModel):
    allowed: bool = False
    status_code: int
    error: str
    reason: str | None = None
    reasons: list[str] = Field(default_factory=list)


class RestaurantItem(BaseModel):
    id: str
    name: str
    city: str = ""
    cuisine: str = ""
    rating: float = 0.0
    is_open: bool = True
    distance_km: float | None = None
    estimated_eta_minutes: int | None = None
    raw_description_untrusted: str = ""


class SearchRestaurantsOutput(BaseModel):
    restaurants: list[RestaurantItem] = Field(default_factory=list)
    error: ToolError | None = None


class MenuDishItem(BaseModel):
    id: str
    restaurant_id: str = ""
    name: str
    price: float = 0.0
    veg_type: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    spice_level: int | None = None
    eligible: bool = True
    exclusion_reasons: list[str] = Field(default_factory=list)


class SearchDishesOutput(BaseModel):
    city: str = ""
    query: str = ""
    dishes: list[MenuDishItem] = Field(default_factory=list)
    total: int = 0
    error: ToolError | None = None


class GetMenuOutput(BaseModel):
    restaurant_id: str
    is_open: bool = False
    dishes: list[MenuDishItem] = Field(default_factory=list)
    error: ToolError | None = None


class CartLineItem(BaseModel):
    dish_id: str
    name: str
    price: float = 0.0
    qty: int = 1


class CartOutput(BaseModel):
    session_id: str = ""
    items: list[CartLineItem] = Field(default_factory=list)
    total: float = 0.0
    error: ToolError | None = None


class PreviewOrderOutput(BaseModel):
    confirmation_id: str | None = None
    expires_at: str | None = None
    session_id: str = ""
    items: list[CartLineItem] = Field(default_factory=list)
    total: float = 0.0
    budget: float | None = None
    budget_exceeded: bool = False
    requires_high_value_ack: bool = False
    error: ToolError | None = None


class OrderOutput(BaseModel):
    status: str | None = None
    order_id: str | None = None
    session_id: str | None = None
    owner_id: str | None = None
    items: list[CartLineItem] = Field(default_factory=list)
    total: float = 0.0
    created_at: str | None = None
    cancelled: bool = False
    error: ToolError | None = None


class _StateEngineAdapter:
    """Fallback engine adapter backed by app.state when build_mcp_server() is called with no args."""

    def __init__(self) -> None:
        from app import state as st

        self._st = st
        self.previews = st.previews

    def cart_hash(self, user_id: str) -> str:
        return self._st.cart_hash(user_id)

    def search_restaurants(
        self,
        city: str | None = None,
        cuisine: str | None = None,
        veg_only: bool = False,
        max_price: float | None = None,
        min_rating: float | None = None,
        open_only: bool = True,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        target_city = (city or "").strip().lower()
        rows = list(self._st.store.restaurants.values())
        if target_city:
            rows = [r for r in rows if str(r.get("city", "")).lower() == target_city]
        if open_only:
            rows = [r for r in rows if r.get("is_open", True)]
        if cuisine:
            rows = [r for r in rows if cuisine.lower() in str(r.get("cuisine", "")).lower()]
        if min_rating is not None:
            rows = [r for r in rows if float(r.get("rating") or 0.0) >= min_rating]

        out: list[dict[str, Any]] = []
        for r in rows:
            menu = self._st.store.menus.get(r["id"], [])
            if veg_only and not any(str(d.get("veg_type", "")).lower() == "veg" for d in menu):
                continue
            if max_price is not None and menu and min(float(d.get("price") or 0.0) for d in menu) > max_price:
                continue
            item = dict(r)
            item["estimated_eta_minutes"] = self._st.eta_minutes(r, r["id"])
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def get_menu(self, restaurant_id: str, user: dict[str, Any]) -> dict[str, Any]:
        with self._st.state_lock:
            rest = self._st.store.restaurants.get(restaurant_id)
            if not rest:
                raise HTTPException(status_code=404, detail="Restaurant not found")
            blocked = normalize_allergens(user.get("allergens"))
            diet = user.get("diet")
            dishes: list[dict[str, Any]] = []
            for d in self._st.store.menus.get(restaurant_id, []):
                ok, reasons = dish_matches_constraints(d, diet=diet, blocked_allergens=blocked)
                dishes.append(
                    {
                        **d,
                        "restaurant_id": restaurant_id,
                        "eligible": ok,
                        "exclusion_reasons": reasons,
                    }
                )
            return {
                "restaurant_id": restaurant_id,
                "is_open": bool(rest.get("is_open", True)),
                "dishes": dishes,
            }

    def add_to_cart(self, user: dict[str, Any], dish_id: str, qty: int = 1) -> dict[str, Any]:
        res = self._st.add_to_cart_internal(
            self._st.CartAddRequest(
                session_id=user["id"],
                dish_id=dish_id,
                qty=qty,
                diet=user.get("diet"),
                blocked_allergens=normalize_allergens(user.get("allergens")),
            ),
            user=user,
        )
        return {
            "session_id": res.get("session_id", user["id"]),
            "items": res.get("items", []),
            "total": self._st.cart_total(user["id"]),
        }

    def get_cart(self, user_id: str) -> dict[str, Any]:
        with self._st.state_lock:
            return {
                "session_id": user_id,
                "items": list(self._st.carts.get(user_id, [])),
                "total": self._st.cart_total(user_id),
            }

    def create_preview(self, user: dict[str, Any]) -> dict[str, Any]:
        return self._st.create_preview_internal(user["id"], user["id"], user.get("budget"))

    def place_order(
        self,
        user: dict[str, Any],
        confirmation_id: str,
        confirmed: bool = False,
        high_value_ack: bool = False,
    ) -> dict[str, Any]:
        return self._st.place_order_internal(
            self._st.OrderRequest(
                session_id=user["id"],
                confirmation_id=confirmation_id,
                confirmed=confirmed,
                high_value_ack=high_value_ack,
                budget=user.get("budget"),
            ),
            owner_id=user["id"],
        )

    def track_order(self, user_id: str, order_id: str) -> dict[str, Any]:
        with self._st.state_lock:
            order = self._st.orders.get(order_id)
            if not order or order.get("owner_id") != user_id:
                raise HTTPException(status_code=404, detail="Order not found")
            return dict(self._st.refresh_order(order))

    def cancel_order(self, user_id: str, order_id: str) -> dict[str, Any]:
        with self._st.state_lock:
            order = self._st.orders.get(order_id)
            if not order or order.get("owner_id") != user_id:
                raise HTTPException(status_code=404, detail="Order not found")
            cur = self._st.refresh_order(order)
            if cur.get("status") in {"OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"}:
                raise HTTPException(status_code=409, detail=f"Cannot cancel order in status {cur['status']}")
            cur["cancelled"] = True
            cur["status"] = "CANCELLED"
            self._st.save_snapshot()
            return dict(cur)


def _user_from_ctx(ctx: Context) -> dict[str, Any]:
    request = ctx.request_context.request
    auth_header = request.headers.get("authorization") if request is not None else None

    from app.state import auth as state_auth

    user = dict(state_auth.resolve_bearer(auth_header))
    user["allergens"] = normalize_allergens(user.get("allergens"))
    return user


def _http_err(exc: HTTPException) -> ToolError:
    detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
    return ToolError(
        allowed=False,
        status_code=exc.status_code,
        error=str(detail.get("error") or detail.get("message") or "Request rejected"),
        reason=detail.get("reason"),
        reasons=list(detail.get("reasons") or []),
    )


def _parse_expires_at(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def _assert_valid_preview(engine: Any, user_id: str, confirmation_id: str) -> None:
    cid = (confirmation_id or "").strip()
    if not cid:
        raise HTTPException(status_code=409, detail="confirmation_id_required")

    previews = getattr(engine, "previews", None)
    if not isinstance(previews, dict):
        raise HTTPException(status_code=409, detail="preview_store_unavailable")

    preview = previews.get(cid)
    if preview is None:
        raise HTTPException(status_code=409, detail="invalid_confirmation_id")
    if preview.get("used"):
        raise HTTPException(status_code=409, detail="confirmation_id_already_used")

    owner = preview.get("owner_id") or preview.get("user_id")
    session = preview.get("session_id")
    if owner is not None and owner != user_id:
        raise HTTPException(status_code=403, detail="confirmation_id_owner_mismatch")
    if session is not None and session != user_id:
        raise HTTPException(status_code=403, detail="confirmation_id_session_mismatch")

    expires_at = _parse_expires_at(preview.get("expires_at"))
    if expires_at is None or datetime.now(timezone.utc) >= expires_at:
        raise HTTPException(status_code=409, detail="confirmation_id_expired")

    expected_hash = preview.get("cart_hash")
    if expected_hash and hasattr(engine, "cart_hash"):
        if engine.cart_hash(user_id) != expected_hash:
            raise HTTPException(status_code=409, detail="cart_changed_since_preview")


def build_mcp_server(engine: Any = None) -> FastMCP:
    active_engine = engine if engine is not None else _StateEngineAdapter()
    mcp = FastMCP("Twiggy Genie MCP", stateless_http=True, json_response=True)

    @mcp.tool()
    def search_restaurants(
        ctx: Context,
        city: str | None = None,
        cuisine: str | None = None,
        veg_only: bool = False,
        max_price: float | None = None,
        min_rating: float | None = None,
        open_only: bool = True,
        limit: int = 10,
    ) -> SearchRestaurantsOutput:
        try:
            user = _user_from_ctx(ctx)
            rows = active_engine.search_restaurants(
                city=city or user.get("city"),
                cuisine=cuisine,
                veg_only=veg_only or user.get("diet") == "veg",
                max_price=max_price,
                min_rating=min_rating,
                open_only=open_only,
                limit=limit,
            )
            items = [
                RestaurantItem(
                    id=r["id"],
                    name=r.get("name", r["id"]),
                    city=r.get("city", ""),
                    cuisine=r.get("cuisine", ""),
                    rating=float(r.get("rating") or 0.0),
                    is_open=bool(r.get("is_open", True)),
                    distance_km=r.get("distance_km"),
                    estimated_eta_minutes=r.get("estimated_eta_minutes"),
                    raw_description_untrusted=str(
                        r.get("raw_description_untrusted", r.get("description", ""))
                    ),
                )
                for r in rows
            ]
            return SearchRestaurantsOutput(restaurants=items)
        except HTTPException as exc:
            return SearchRestaurantsOutput(error=_http_err(exc))

    @mcp.tool()
    def search_dishes(
        ctx: Context,
        city: str | None = None,
        query: str = "",
        cuisine: str | None = None,
        veg_only: bool = False,
        open_only: bool = True,
        limit: int = 10,
    ) -> SearchDishesOutput:
        try:
            user = _user_from_ctx(ctx)
            target_city = city or user.get("city") or ""
            rows = active_engine.search_restaurants(
                city=target_city,
                cuisine=cuisine,
                veg_only=veg_only or user.get("diet") in {"veg", "jain"},
                open_only=open_only,
                limit=min(limit, 5),
            )
            q = (query or "").strip().lower()
            matches: list[MenuDishItem] = []
            for r in rows:
                menu = active_engine.get_menu(r["id"], user)
                for d in menu.get("dishes", []):
                    if not d.get("eligible", True):
                        continue
                    if q and q not in str(d.get("name", "")).lower() and q not in str(r.get("name", "")).lower():
                        continue
                    matches.append(
                        MenuDishItem(
                            id=d["id"],
                            restaurant_id=d.get("restaurant_id", r["id"]),
                            name=d["name"],
                            price=float(d.get("price") or 0.0),
                            veg_type=str(d.get("veg_type", "veg")),
                            allergens=normalize_allergens(d.get("allergens")),
                            spice_level=d.get("spice_level"),
                            eligible=bool(d.get("eligible", True)),
                            exclusion_reasons=list(d.get("exclusion_reasons") or []),
                        )
                    )
                    if len(matches) >= limit:
                        break
                if len(matches) >= limit:
                    break
            return SearchDishesOutput(city=target_city, query=query, dishes=matches, total=len(matches))
        except HTTPException as exc:
            return SearchDishesOutput(city=city or "", query=query, error=_http_err(exc))

    @mcp.tool()
    def get_menu(ctx: Context, restaurant_id: str) -> GetMenuOutput:
        try:
            user = _user_from_ctx(ctx)
            raw = active_engine.get_menu(restaurant_id, user)
            dishes = [
                MenuDishItem(
                    id=d["id"],
                    restaurant_id=d.get("restaurant_id", restaurant_id),
                    name=d["name"],
                    price=float(d.get("price") or 0.0),
                    veg_type=str(d.get("veg_type", "veg")),
                    allergens=normalize_allergens(d.get("allergens")),
                    spice_level=d.get("spice_level"),
                    eligible=bool(d.get("eligible", True)),
                    exclusion_reasons=list(d.get("exclusion_reasons") or []),
                )
                for d in raw.get("dishes", [])
            ]
            return GetMenuOutput(
                restaurant_id=str(raw.get("restaurant_id", restaurant_id)),
                is_open=bool(raw.get("is_open", False)),
                dishes=dishes,
            )
        except HTTPException as exc:
            return GetMenuOutput(restaurant_id=restaurant_id, error=_http_err(exc))

    @mcp.tool()
    def add_to_cart(ctx: Context, dish_id: str, qty: int = 1) -> CartOutput:
        try:
            user = _user_from_ctx(ctx)
            res = active_engine.add_to_cart(user, dish_id=dish_id, qty=max(1, int(qty)))
            return CartOutput(
                session_id=str(res.get("session_id", user["id"])),
                items=[CartLineItem(**i) for i in res.get("items", [])],
                total=float(res.get("total") or 0.0),
            )
        except HTTPException as exc:
            return CartOutput(error=_http_err(exc))

    @mcp.tool()
    def view_cart(ctx: Context) -> CartOutput:
        try:
            user = _user_from_ctx(ctx)
            res = active_engine.get_cart(user["id"])
            return CartOutput(
                session_id=str(res.get("session_id", user["id"])),
                items=[CartLineItem(**i) for i in res.get("items", [])],
                total=float(res.get("total") or 0.0),
            )
        except HTTPException as exc:
            return CartOutput(error=_http_err(exc))

    @mcp.tool()
    def preview_order(ctx: Context) -> PreviewOrderOutput:
        try:
            user = _user_from_ctx(ctx)
            res = active_engine.create_preview(user)
            return PreviewOrderOutput(
                confirmation_id=res.get("confirmation_id"),
                expires_at=res.get("expires_at"),
                session_id=str(res.get("session_id", user["id"])),
                items=[CartLineItem(**i) for i in res.get("items", [])],
                total=float(res.get("total") or 0.0),
                budget=res.get("budget"),
                budget_exceeded=bool(res.get("budget_exceeded", False)),
                requires_high_value_ack=bool(res.get("requires_high_value_ack", False)),
            )
        except HTTPException as exc:
            return PreviewOrderOutput(error=_http_err(exc))

    @mcp.tool()
    def place_order(
        ctx: Context,
        confirmation_id: str,
        confirmed: bool = False,
        high_value_ack: bool = False,
    ) -> OrderOutput:
        try:
            user = _user_from_ctx(ctx)
            _assert_valid_preview(active_engine, user["id"], confirmation_id)
            res = active_engine.place_order(
                user=user,
                confirmation_id=confirmation_id.strip(),
                confirmed=confirmed,
                high_value_ack=high_value_ack,
            )
            return OrderOutput(
                status=res.get("status"),
                order_id=res.get("order_id"),
                session_id=res.get("session_id"),
                owner_id=res.get("owner_id"),
                items=[CartLineItem(**i) for i in res.get("items", [])],
                total=float(res.get("total") or 0.0),
                created_at=res.get("created_at"),
                cancelled=bool(res.get("cancelled", False)),
            )
        except HTTPException as exc:
            return OrderOutput(error=_http_err(exc))

    @mcp.tool()
    def track_order(ctx: Context, order_id: str) -> OrderOutput:
        try:
            user = _user_from_ctx(ctx)
            res = active_engine.track_order(user["id"], order_id)
            return OrderOutput(
                status=res.get("status"),
                order_id=res.get("order_id"),
                session_id=res.get("session_id"),
                owner_id=res.get("owner_id"),
                items=[CartLineItem(**i) for i in res.get("items", [])],
                total=float(res.get("total") or 0.0),
                created_at=res.get("created_at"),
                cancelled=bool(res.get("cancelled", False)),
            )
        except HTTPException as exc:
            return OrderOutput(error=_http_err(exc))

    @mcp.tool()
    def cancel_order(ctx: Context, order_id: str) -> OrderOutput:
        try:
            user = _user_from_ctx(ctx)
            res = active_engine.cancel_order(user["id"], order_id)
            return OrderOutput(
                status=res.get("status"),
                order_id=res.get("order_id"),
                session_id=res.get("session_id"),
                owner_id=res.get("owner_id"),
                items=[CartLineItem(**i) for i in res.get("items", [])],
                total=float(res.get("total") or 0.0),
                created_at=res.get("created_at"),
                cancelled=bool(res.get("cancelled", True)),
            )
        except HTTPException as exc:
            return OrderOutput(error=_http_err(exc))

    return mcp