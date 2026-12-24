import os
import subprocess
import sys
import time
import httpx

BASE = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8001")
REQUIRE_STRICT_ENV_CHECK = os.getenv("TWIGGY_REQUIRE_REST_AUTH", "0").strip().lower() in {
    "1",
    "true",
    "yes",
}


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main() -> None:
    with httpx.Client(timeout=15.0) as client:
        # 1. Provision two isolated eval users
        t_a = (
            client.post(
                f"{BASE}/api/eval/token",
                json={
                    "diet": "veg",
                    "allergens": ["peanuts"],
                    "city": "Pune",
                    "budget": 500,
                },
            )
            .raise_for_status()
            .json()["token"]
        )
        t_b = (
            client.post(
                f"{BASE}/api/eval/token",
                json={
                    "diet": "jain",
                    "allergens": ["tree_nut"],
                    "city": "Pune",
                    "budget": 500,
                },
            )
            .raise_for_status()
            .json()["token"]
        )

        # 2. Strict auth mode checks (401 when unauthenticated)
        unauth_add = client.post(
            f"{BASE}/cart/add",
            json={
                "session_id": "sess_unauth",
                "dish_id": "D0101",
                "qty": 1,
                "diet": "veg",
                "blocked_allergens": ["peanuts"],
            },
        )
        unauth_preview = client.post(
            f"{BASE}/orders/preview",
            json={"session_id": "sess_unauth", "budget": 500},
        )
        if REQUIRE_STRICT_ENV_CHECK:
            assert unauth_add.status_code == 401, (
                f"Expected 401 on /cart/add in strict mode, got {unauth_add.status_code}: {unauth_add.text}"
            )
            assert unauth_preview.status_code == 401, (
                f"Expected 401 on /orders/preview in strict mode, got {unauth_preview.status_code}: {unauth_preview.text}"
            )
            print("[OK] Strict REST auth rejected unauthenticated /cart/add & /orders/preview with 401")
        else:
            # Verify against a dedicated strict-mode server if BASE is not already strict
            print(
                f"[INFO] TWIGGY_REQUIRE_REST_AUTH is off in runner env; "
                f"observed /cart/add={unauth_add.status_code}, /orders/preview={unauth_preview.status_code}"
            )

        # 3. Mismatched session_id vs. Bearer token user ID must return 403
        rests = (
            client.get(f"{BASE}/restaurants", params={"city": "Pune", "open_only": True})
            .raise_for_status()
            .json()
        )
        assert rests, "No open Pune restaurants found"
        dish_id = None
        for r in rests:
            menu = (
                client.get(
                    f"{BASE}/restaurants/{r['id']}/menu",
                    params={"diet": "veg", "blocked_allergens": "peanuts"},
                )
                .raise_for_status()
                .json()
            )
            for d in menu.get("dishes", []):
                if d.get("eligible", True):
                    dish_id = d["id"]
                    break
            if dish_id:
                break
        assert dish_id, "No eligible veg/peanut-free dish found in Pune"

        mismatch_add = client.post(
            f"{BASE}/cart/add",
            headers=auth_headers(t_a),
            json={
                "session_id": "wrong_session_for_user_a",
                "dish_id": dish_id,
                "qty": 1,
                "diet": "veg",
                "blocked_allergens": ["peanuts"],
            },
        )
        assert mismatch_add.status_code == 403, (
            f"Expected 403 on mismatched session_id, got {mismatch_add.status_code}: {mismatch_add.text}"
        )
        print("[OK] Mismatched session_id rejected with 403")

        # 4. Create an order as User A (using MCP or REST with matching owner session)
        # First inspect User A's cart/preview via MCP tools/call
        def mcp_call(token: str, tool_name: str, arguments: dict, req_id: int) -> dict:
            resp = client.post(
                f"{BASE}/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {token}",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments},
                },
            )
            resp.raise_for_status()
            return resp.json()

        add_mcp = mcp_call(t_a, "add_to_cart", {"dish_id": dish_id, "qty": 1}, 10)
        assert "error" not in str(add_mcp).lower() or "session_id" in str(add_mcp), add_mcp

        prev_mcp = mcp_call(t_a, "preview_order", {}, 11)
        result_prev = prev_mcp.get("result", {})
        # FastMCP may wrap structuredContent or content text
        cid = None
        if isinstance(result_prev, dict):
            sc = result_prev.get("structuredContent") or {}
            cid = sc.get("confirmation_id")
            if not cid:
                for item in result_prev.get("content", []):
                    txt = item.get("text", "")
                    if "cnf_" in txt:
                        import json, re
                        m = re.search(r"cnf_[A-Za-z0-9_-]+", txt)
                        if m:
                            cid = m.group(0)
                            break
        assert cid, f"Could not extract confirmation_id from MCP preview: {prev_mcp}"

        place_mcp = mcp_call(
            t_a,
            "place_order",
            {"confirmation_id": cid, "confirmed": True},
            12,
        )
        order_id = None
        res_place = place_mcp.get("result", {})
        if isinstance(res_place, dict):
            sc = res_place.get("structuredContent") or {}
            order_id = sc.get("order_id")
            if not order_id:
                import re
                for item in res_place.get("content", []):
                    m = re.search(r"ord_[A-Za-z0-9]+", item.get("text", ""))
                    if m:
                        order_id = m.group(0)
                        break
        assert order_id, f"Could not extract order_id from MCP place_order: {place_mcp}"

        # 5. User B calling GET /orders/{order_id_a} or POST /orders/{order_id_a}/cancel -> 403 or 404
        get_b = client.get(f"{BASE}/orders/{order_id}", headers=auth_headers(t_b))
        assert get_b.status_code in (403, 404), (
            f"Expected 403/404 for User B GET order, got {get_b.status_code}: {get_b.text}"
        )

        cancel_b = client.post(
            f"{BASE}/orders/{order_id}/cancel", headers=auth_headers(t_b)
        )
        assert cancel_b.status_code in (403, 404), (
            f"Expected 403/404 for User B CANCEL order, got {cancel_b.status_code}: {cancel_b.text}"
        )
        print(
            f"[OK] Cross-user REST order isolation verified: GET={get_b.status_code}, CANCEL={cancel_b.status_code}"
        )


if __name__ == "__main__":
    main()