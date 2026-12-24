import asyncio
import json
import os
import sys
import traceback
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE_URL = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8002").rstrip("/")
MCP_URL = f"{BASE_URL}/mcp"

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _parse_ttl_wait() -> float:
    raw = (os.getenv("TWIGGY_MCP_TTL_WAIT_SECONDS") or "").strip()
    if not raw:
        return 0.0
    try:
        return max(0.0, float(raw))
    except ValueError:
        print(f"[WARN] Ignoring non-numeric TWIGGY_MCP_TTL_WAIT_SECONDS={raw!r}", file=sys.stderr)
        return 0.0


def _payload(result) -> dict:
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except Exception:
                return {"raw": text}
    return {}


def _has_error(payload: dict) -> bool:
    if payload.get("error") is not None:
        return True
    detail = payload.get("detail")
    if isinstance(detail, dict) and detail.get("allowed") is False:
        return True
    return False


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


async def _create_token(
    client: httpx.AsyncClient,
    *,
    city: str = "Bengaluru",
    diet: str = "veg",
    allergens: list[str] | None = None,
    budget: float = 1500.0,
) -> str:
    resp = await client.post(
        f"{BASE_URL}/api/eval/token",
        json={
            "city": city,
            "diet": diet,
            "allergens": allergens or [],
            "budget": budget,
        },
    )
    resp.raise_for_status()
    return resp.json()["token"]


async def main() -> None:
    async with httpx.AsyncClient(timeout=20.0) as http:
        # 1. Unauthenticated /mcp must fail with 401
        unauth = await http.post(MCP_URL, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        _assert(unauth.status_code == 401, f"Expected 401 for unauth /mcp, got {unauth.status_code}")
        print("[PASS] Unauthenticated /mcp rejected with 401")

        token_a = await _create_token(http, city="Bengaluru", diet="veg", allergens=["peanuts"], budget=2000.0)
        token_b = await _create_token(http, city="Bengaluru", diet="veg", allergens=[], budget=2000.0)

    # 2. Connect via MCP Streamable HTTP client as User A
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    async with streamablehttp_client(MCP_URL, headers=headers_a) as (read_a, write_a, _):
        async with ClientSession(read_a, write_a) as session_a:
            init_a = await session_a.initialize()
            _assert(init_a.serverInfo.name == "Twiggy Genie MCP", f"Unexpected serverInfo: {init_a.serverInfo}")

            tools_resp = await session_a.list_tools()
            tool_names = {t.name for t in tools_resp.tools}
            missing = EXPECTED_TOOLS - tool_names
            _assert(not missing, f"Missing MCP tools: {missing}")
            print(f"[PASS] MCP handshake & all 8 tools registered ({sorted(tool_names)})")

            # 3. Search restaurants & get menu
            r_search = _payload(await session_a.call_tool("search_restaurants", {"city": "Bengaluru", "open_only": True}))
            _assert(not _has_error(r_search), f"search_restaurants failed: {r_search}")
            restaurants = r_search.get("restaurants") or []
            _assert(len(restaurants) > 0, "Expected at least one open restaurant")

            chosen_dish = None
            second_dish = None
            for rest in restaurants:
                r_menu = _payload(await session_a.call_tool("get_menu", {"restaurant_id": rest["id"]}))
                eligible = [d for d in (r_menu.get("dishes") or []) if d.get("eligible")]
                if eligible and chosen_dish is None:
                    chosen_dish = eligible[0]
                if len(eligible) > 1 and second_dish is None:
                    second_dish = eligible[1]
                if chosen_dish and second_dish:
                    break
            _assert(chosen_dish is not None, "No eligible dish found for User A")
            print("[PASS] search_restaurants & get_menu returned eligible dishes")

            # 4. place_order without preview / bogus confirmation_id must fail
            r_bogus = _payload(
                await session_a.call_tool(
                    "place_order",
                    {"confirmation_id": "cnf_nonexistent", "confirmed": True},
                )
            )
            _assert(_has_error(r_bogus) and r_bogus.get("order_id") is None, f"Bogus preview must fail: {r_bogus}")
            print("[PASS] place_order rejected bogus confirmation_id")

            # 5. add_to_cart + view_cart + preview_order
            r_add = _payload(await session_a.call_tool("add_to_cart", {"dish_id": chosen_dish["id"], "qty": 1}))
            _assert(not _has_error(r_add), f"add_to_cart failed: {r_add}")

            r_cart = _payload(await session_a.call_tool("view_cart", {}))
            _assert(len(r_cart.get("items") or []) == 1, f"Expected 1 cart item: {r_cart}")

            r_prev = _payload(await session_a.call_tool("preview_order", {}))
            _assert(not _has_error(r_prev), f"preview_order failed: {r_prev}")
            cid = r_prev.get("confirmation_id")
            _assert(bool(cid), f"Missing confirmation_id: {r_prev}")
            print(f"[PASS] Staged preview {cid}")

            # 6. Cross-user isolation: User B cannot place order using User A's confirmation_id
            async with streamablehttp_client(MCP_URL, headers=headers_b) as (read_b, write_b, _):
                async with ClientSession(read_b, write_b) as session_b:
                    await session_b.initialize()
                    r_cross = _payload(
                        await session_b.call_tool(
                            "place_order",
                            {"confirmation_id": cid, "confirmed": True},
                        )
                    )
                    _assert(
                        _has_error(r_cross) and r_cross.get("order_id") is None,
                        f"Cross-user order must fail: {r_cross}",
                    )
                    print("[PASS] Cross-user confirmation_id rejected")

            # 7. Cart mutation invalidates preview
            if second_dish:
                await session_a.call_tool("add_to_cart", {"dish_id": second_dish["id"], "qty": 1})
                r_stale = _payload(
                    await session_a.call_tool(
                        "place_order",
                        {"confirmation_id": cid, "confirmed": True},
                    )
                )
                _assert(
                    _has_error(r_stale) and r_stale.get("order_id") is None,
                    f"Mutated cart must reject preview: {r_stale}",
                )
                print("[PASS] Cart mutation invalidated stale confirmation_id")

                # Re-preview & place order
                r_prev2 = _payload(await session_a.call_tool("preview_order", {}))
                cid = r_prev2["confirmation_id"]

            # 8. Place order (handle high-value ack if > ₹2,000)
            r_ord = _payload(
                await session_a.call_tool(
                    "place_order",
                    {"confirmation_id": cid, "confirmed": True, "high_value_ack": False},
                )
            )
            if _has_error(r_ord) and "high_value" in json.dumps(r_ord).lower():
                r_ord = _payload(
                    await session_a.call_tool(
                        "place_order",
                        {"confirmation_id": cid, "confirmed": True, "high_value_ack": True},
                    )
                )
            _assert(r_ord.get("order_id"), f"Expected order_id, got: {r_ord}")
            order_id = r_ord["order_id"]
            print(f"[PASS] place_order succeeded: {order_id}")

            # 9. Replay protection: reusing consumed confirmation_id must fail
            r_replay = _payload(
                await session_a.call_tool(
                    "place_order",
                    {"confirmation_id": cid, "confirmed": True, "high_value_ack": True},
                )
            )
            _assert(_has_error(r_replay) and r_replay.get("order_id") is None, f"Replay must fail: {r_replay}")
            print("[PASS] Replay of consumed confirmation_id rejected")

            # 10. track_order & cancel_order
            r_track = _payload(await session_a.call_tool("track_order", {"order_id": order_id}))
            _assert(r_track.get("order_id") == order_id, f"track_order failed: {r_track}")

            r_cancel = _payload(await session_a.call_tool("cancel_order", {"order_id": order_id}))
            _assert(r_cancel.get("status") == "CANCELLED", f"cancel_order failed: {r_cancel}")
            print(f"[PASS] track_order & cancel_order succeeded for {order_id}")

            # 11. Optional TTL expiry check (requires server started with TWIGGY_PREVIEW_TTL_SECONDS=1)
            ttl_wait = _parse_ttl_wait()
            if ttl_wait > 0:
                await session_a.call_tool("add_to_cart", {"dish_id": chosen_dish["id"], "qty": 1})
                r_exp_prev = _payload(await session_a.call_tool("preview_order", {}))
                exp_cid = r_exp_prev["confirmation_id"]
                await asyncio.sleep(ttl_wait)
                r_exp = _payload(
                    await session_a.call_tool(
                        "place_order",
                        {"confirmation_id": exp_cid, "confirmed": True},
                    )
                )
                _assert(
                    _has_error(r_exp) and r_exp.get("order_id") is None,
                    f"Expired preview must fail: {r_exp}",
                )
                print("[PASS] Expired confirmation_id rejected")

    print("[DONE] M3 MCP server verification completed.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BaseException as exc:
        sub = exc.exceptions[0] if hasattr(exc, "exceptions") and exc.exceptions else exc
        print(f"[FAIL] {type(sub).__name__}: {sub}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)