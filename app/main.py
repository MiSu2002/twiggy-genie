import asyncio
from contextlib import asynccontextmanager
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.mcp_server import build_mcp_server
from app.routers import auth as auth_router
from app.routers import cart as cart_router
from app.routers import catalog as catalog_router
from app.routers import orders as orders_router
from app.routers import genie as genie_router
from app.routers.catalog import get_menu_endpoint, list_restaurants
from app.state import (
    CartAddRequest,
    OrderRequest,
    add_to_cart_internal,
    auth,
    cart_total,
    carts,
    create_preview_internal,
    load_snapshot,
    orders,
    place_order_internal,
    refresh_order,
    save_snapshot,
    state_lock,
)
from app.store import normalize_allergens

logger = logging.getLogger("twiggy.main")

# --- Streamable HTTP MCP Server at /mcp (M3) ---
mcp_app: Any = None
mcp_session_manager: Any = None
mcp: Any = None

try:
    _built = build_mcp_server()
    if isinstance(_built, tuple) and len(_built) == 2:
        mcp_app, mcp_session_manager = _built
    elif _built is not None and hasattr(_built, "streamable_http_app"):
        mcp = _built
        mcp_app = mcp.streamable_http_app()
        mcp_session_manager = getattr(mcp, "session_manager", None)
    else:
        from mcp.server.fastmcp import FastMCP
        from mcp.server.fastmcp.server import Context

        mcp = FastMCP("Twiggy Genie MCP", stateless_http=True, json_response=True)

        def _mcp_user(ctx: Context) -> dict[str, Any]:
            req = ctx.request_context.request
            return auth.resolve_bearer(req.headers.get("authorization") if req else None)

        @mcp.tool()
        def search_restaurants(
            ctx: Context,
            city: str | None = None,
            cuisine: str | None = None,
            veg_only: bool = False,
            max_price: float | None = None,
            min_rating: float | None = None,
            open_only: bool = True,
        ) -> dict[str, Any]:
            user = _mcp_user(ctx)
            return {
                "restaurants": list_restaurants(
                    city or user["city"], cuisine, veg_only, max_price, min_rating, open_only
                )
            }

        @mcp.tool()
        def get_menu(ctx: Context, restaurant_id: str) -> dict[str, Any]:
            user = _mcp_user(ctx)
            return get_menu_endpoint(
                restaurant_id, diet=user["diet"], blocked_allergens=",".join(user["allergens"])
            )

        @mcp.tool()
        def add_to_cart(ctx: Context, dish_id: str, qty: int = 1) -> dict[str, Any]:
            user = _mcp_user(ctx)
            try:
                return add_to_cart_internal(
                    CartAddRequest(
                        session_id=user["id"],
                        dish_id=dish_id,
                        qty=qty,
                        diet=user["diet"],
                        blocked_allergens=normalize_allergens(user.get("allergens")),
                    ),
                    user=user,
                )
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
                return {"error": exc.status_code, "detail": {"allowed": False, "status_code": exc.status_code, **detail}}

        @mcp.tool()
        def view_cart(ctx: Context) -> dict[str, Any]:
            user = _mcp_user(ctx)
            with state_lock:
                return {
                    "session_id": user["id"],
                    "items": list(carts.get(user["id"], [])),
                    "total": cart_total(user["id"]),
                }

        @mcp.tool()
        def preview_order(ctx: Context) -> dict[str, Any]:
            user = _mcp_user(ctx)
            try:
                return create_preview_internal(user["id"], user["id"], user["budget"])
            except HTTPException as exc:
                return {"error": exc.status_code, "detail": exc.detail}

        @mcp.tool()
        def place_order(
            ctx: Context,
            confirmation_id: str,
            confirmed: bool = False,
            high_value_ack: bool = False,
        ) -> dict[str, Any]:
            user = _mcp_user(ctx)
            try:
                return place_order_internal(
                    OrderRequest(
                        session_id=user["id"],
                        confirmation_id=confirmation_id,
                        confirmed=confirmed,
                        high_value_ack=high_value_ack,
                        budget=user["budget"],
                    ),
                    owner_id=user["id"],
                )
            except HTTPException as exc:
                return {"error": exc.status_code, "detail": exc.detail}

        @mcp.tool()
        def track_order(ctx: Context, order_id: str) -> dict[str, Any]:
            user = _mcp_user(ctx)
            with state_lock:
                order = orders.get(order_id)
                if not order or order["owner_id"] != user["id"]:
                    return {"error": 404, "detail": "Order not found"}
                return dict(refresh_order(order))

        @mcp.tool()
        def cancel_order(ctx: Context, order_id: str) -> dict[str, Any]:
            user = _mcp_user(ctx)
            with state_lock:
                order = orders.get(order_id)
                if not order or order["owner_id"] != user["id"]:
                    return {"error": 404, "detail": "Order not found"}
                current = refresh_order(order)
                if current["status"] in {"OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"}:
                    return {"error": 409, "detail": f"Cannot cancel order in status {current['status']}"}
                current["cancelled"] = True
                current["status"] = "CANCELLED"
                save_snapshot()
                return dict(current)

        mcp_app = mcp.streamable_http_app()
        mcp_session_manager = mcp.session_manager
except Exception:
    logger.exception("Failed to initialize M3 MCP server at /mcp")
    mcp_app = None
    mcp_session_manager = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    load_snapshot()
    stop = asyncio.Event()

    async def _sim():
        while not stop.is_set():
            await asyncio.sleep(10)
            with state_lock:
                changed = False
                for order in orders.values():
                    if not order.get("cancelled") and order.get("status") != "DELIVERED":
                        order["sim_elapsed_seconds"] = float(order.get("sim_elapsed_seconds") or 0) + 10
                        refresh_order(order)
                        changed = True
                if changed:
                    save_snapshot()

    task = asyncio.create_task(_sim())
    if mcp_session_manager is not None:
        async with mcp_session_manager.run():
            try:
                yield
            finally:
                stop.set()
                task.cancel()
                save_snapshot()
    else:
        try:
            yield
        finally:
            stop.set()
            task.cancel()
            save_snapshot()


app = FastAPI(title="Twiggy Genie Commerce API", lifespan=lifespan)


@app.middleware("http")
async def mcp_bearer_gate(request: Request, call_next):
    path = request.url.path
    if path == "/mcp" or path.startswith("/mcp/"):
        if mcp_app is None:
            return JSONResponse(status_code=503, content={"detail": "MCP server unavailable"})
        try:
            auth.resolve_bearer(request.headers.get("authorization"))
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return await call_next(request)


if mcp_app is not None:
    @app.api_route("/mcp", methods=["GET", "POST", "DELETE", "HEAD", "OPTIONS"])
    @app.api_route("/mcp/{path:path}", methods=["GET", "POST", "DELETE", "HEAD", "OPTIONS"])
    async def mcp_proxy(request: Request, path: str = ""):
        scope = dict(request.scope)
        scope["path"] = "/mcp"
        scope["raw_path"] = b"/mcp"
        await mcp_app(scope, request.receive, request._send)
        return None


app.include_router(auth_router.router)
app.include_router(catalog_router.router)
app.include_router(cart_router.router)
app.include_router(orders_router.router)
app.include_router(genie_router.router)