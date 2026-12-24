import os
import time
import httpx

BASE = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8000")
MCP_URL = f"{BASE}/mcp"
REST_TOKEN = os.getenv("TWIGGY_REST_TOKEN", "").strip()


def rest_headers(token: str | None = None) -> dict[str, str]:
    tok = token or REST_TOKEN
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def mcp_rpc(
    client: httpx.Client,
    token: str | None,
    method: str,
    params: dict | None = None,
    req_id: int = 1,
):
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
    return client.post(MCP_URL, json=payload, headers=headers)


def provision_eval_user(client: httpx.Client, payload: dict, fallback_session: str) -> tuple[str, str]:
    data = client.post(f"{BASE}/api/eval/token", json=payload).raise_for_status().json()
    token = data["token"]
    session_id = data.get("user_id") or data.get("session_id") or fallback_session
    return token, session_id


def main():
    with httpx.Client(timeout=15.0) as client:
        # 1. Unauthenticated /mcp must fail
        unauth = mcp_rpc(
            client,
            None,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "verify", "version": "0.1"},
            },
        )
        assert unauth.status_code in (401, 403), (
            f"Expected 401/403 on /mcp, got {unauth.status_code}"
        )
        print("[OK] Unauthenticated /mcp rejected:", unauth.status_code)

        # 2. Provision two isolated eval users
        t_a, session_a = provision_eval_user(
            client,
            {
                "diet": "veg",
                "allergens": ["peanuts"],
                "city": "Pune",
                "budget": 500,
            },
            "verify_sess_a",
        )
        t_b, session_b = provision_eval_user(
            client,
            {
                "diet": "jain",
                "allergens": ["tree_nut"],
                "city": "Pune",
                "budget": 500,
            },
            "verify_sess_b",
        )
        headers_a = rest_headers(t_a)
        headers_b = rest_headers(t_b)
        print("[OK] Provisioned eval tokens A & B")

        # 3. MCP initialize + tools/list (all 8 required tools)
        init_resp = mcp_rpc(
            client,
            t_a,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "verify", "version": "0.1"},
            },
        )
        assert init_resp.status_code == 200, (
            f"MCP init failed: {init_resp.status_code} {init_resp.text}"
        )

        tools_resp = mcp_rpc(client, t_a, "tools/list", {}, req_id=2)
        assert tools_resp.status_code == 200, (
            f"tools/list failed: {tools_resp.status_code} {tools_resp.text}"
        )
        tool_names = {
            t["name"] for t in tools_resp.json().get("result", {}).get("tools", [])
        }
        expected_tools = {
            "search_restaurants",
            "get_menu",
            "add_to_cart",
            "view_cart",
            "preview_order",
            "place_order",
            "track_order",
            "cancel_order",
        }
        missing = expected_tools - tool_names
        assert not missing, f"Missing MCP tools: {missing}"
        print("[OK] /mcp lists all 8 tools")

        # 4. Find an open restaurant & eligible dish in Pune
        rests = (
            client.get(
                f"{BASE}/restaurants", params={"city": "Pune", "open_only": True}
            )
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

        # 5. Cart & confirmation_id checks
        add_a = client.post(
            f"{BASE}/cart/add",
            json={
                "session_id": session_a,
                "dish_id": dish_id,
                "qty": 1,
                "diet": "veg",
                "blocked_allergens": ["peanuts"],
            },
            headers=headers_a,
        )
        assert add_a.status_code == 200, f"dish={dish_id} [{add_a.status_code}] {add_a.text}"

        prev_a = (
            client.post(
                f"{BASE}/orders/preview",
                json={"session_id": session_a, "budget": 500},
                headers=headers_a,
            )
            .raise_for_status()
            .json()
        )
        cid_a = prev_a["confirmation_id"]

        # Bogus confirmation_id rejected
        bad_order = client.post(
            f"{BASE}/orders",
            json={
                "session_id": session_a,
                "confirmation_id": "cnf_bogus",
                "confirmed": True,
            },
            headers=headers_a,
        )
        assert bad_order.status_code in (403, 404, 409), (
            f"[{bad_order.status_code}] {bad_order.text}"
        )

        # Reuse after cart mutation rejected
        drift_add = client.post(
            f"{BASE}/cart/add",
            json={
                "session_id": session_a,
                "dish_id": dish_id,
                "qty": 1,
                "diet": "veg",
                "blocked_allergens": ["peanuts"],
            },
            headers=headers_a,
        )
        assert drift_add.status_code == 200, f"[{drift_add.status_code}] {drift_add.text}"

        drift_order = client.post(
            f"{BASE}/orders",
            json={
                "session_id": session_a,
                "confirmation_id": cid_a,
                "confirmed": True,
            },
            headers=headers_a,
        )
        assert drift_order.status_code == 409, (
            f"[{drift_order.status_code}] {drift_order.text}"
        )
        print("[OK] Invalid & cart-drifted confirmation_ids rejected")

        # 6. Fresh preview -> place_order -> lifecycle progression
        prev_a2 = (
            client.post(
                f"{BASE}/orders/preview",
                json={"session_id": session_a, "budget": 500},
                headers=headers_a,
            )
            .raise_for_status()
            .json()
        )
        placed = client.post(
            f"{BASE}/orders",
            json={
                "session_id": session_a,
                "confirmation_id": prev_a2["confirmation_id"],
                "confirmed": True,
            },
            headers=headers_a,
        )
        assert placed.status_code == 200, f"[{placed.status_code}] {placed.text}"
        order_id = placed.json()["order_id"]

        # Reusing consumed confirmation_id must fail
        reuse = client.post(
            f"{BASE}/orders",
            json={
                "session_id": session_a,
                "confirmation_id": prev_a2["confirmation_id"],
                "confirmed": True,
            },
            headers=headers_a,
        )
        assert reuse.status_code == 409, f"[{reuse.status_code}] {reuse.text}"

        # Advance simulator through stages (requires bearer token on /sim-tick)
        seen = [placed.json()["status"]]
        for _ in range(5):
            tick = client.post(
                f"{BASE}/orders/{order_id}/sim-tick",
                params={"seconds": 12},
                headers=headers_a,
            )
            if tick.status_code == 200:
                st = tick.json()["status"]
                if not seen or seen[-1] != st:
                    seen.append(st)
            time.sleep(0.05)
        print("[OK] Order lifecycle observed:", " -> ".join(seen))

        # 7. Cross-user MCP isolation check (User B cannot track User A's order)
        mcp_track_b = mcp_rpc(
            client,
            t_b,
            "tools/call",
            {"name": "track_order", "arguments": {"order_id": order_id}},
            req_id=3,
        )
        if mcp_track_b.status_code == 200:
            body_text = mcp_track_b.text
            assert "404" in body_text or "not found" in body_text.lower(), (
                f"Expected cross-user isolation on track_order, got: {body_text}"
            )
            print("[OK] Cross-user MCP order isolation verified")

        # 8. Closed restaurant check (if any closed restaurant exists)
        closed = [
            r
            for r in client.get(
                f"{BASE}/restaurants", params={"open_only": False}
            ).json()
            if not r.get("is_open")
        ]
        if closed:
            c_menu = client.get(f"{BASE}/restaurants/{closed[0]['id']}/menu").json()
            if c_menu.get("dishes"):
                c_add = client.post(
                    f"{BASE}/cart/add",
                    json={
                        "session_id": session_b,
                        "dish_id": c_menu["dishes"][0]["id"],
                        "qty": 1,
                    },
                    headers=headers_b,
                )
                assert c_add.status_code == 409, f"[{c_add.status_code}] {c_add.text}"
                print("[OK] Closed restaurant rejected on /cart/add")


if __name__ == "__main__":
    main()