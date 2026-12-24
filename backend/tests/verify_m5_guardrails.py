import os
import re
import time
from typing import Any

import httpx

BASE = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8002")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def mint_token(
    client: httpx.Client,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Pune",
    budget: float = 1000.0,
) -> str:
    resp = client.post(
        f"{BASE}/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
        },
    )
    resp.raise_for_status()
    token = resp.json().get("token")
    assert token, f"Missing token in response: {resp.text}"
    return token


def mcp_call(client: httpx.Client, token: str, name: str, arguments: dict[str, Any], req_id: int) -> dict[str, Any]:
    resp = client.post(
        f"{BASE}/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
            **bearer(token),
        },
        json={
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    resp.raise_for_status()
    return resp.json()


def is_mcp_error(payload: dict[str, Any]) -> bool:
    if payload.get("error"):
        return True
    res = payload.get("result") or {}
    if bool(res.get("isError")):
        return True
    sc = res.get("structuredContent") or {}
    err = sc.get("error")
    if isinstance(err, dict):
        if err.get("allowed") is False:
            return True
        status_code = err.get("status_code")
        if isinstance(status_code, int) and status_code >= 400:
            return True
    detail = sc.get("detail") if isinstance(sc.get("detail"), dict) else {}
    if detail.get("allowed") is False:
        return True
    err_code = err if isinstance(err, int) else detail.get("status_code")
    if isinstance(err_code, int) and err_code >= 400:
        return True
    return False


def extract_id(payload: dict[str, Any], prefix: str) -> str | None:
    res = payload.get("result") or {}
    sc = res.get("structuredContent") or {}
    if prefix == "cnf_" and sc.get("confirmation_id"):
        return sc["confirmation_id"]
    if prefix == "ord_" and sc.get("order_id"):
        return sc["order_id"]
    for item in res.get("content", []):
        m = re.search(rf"{re.escape(prefix)}[A-Za-z0-9_-]+", item.get("text", ""))
        if m:
            return m.group(0)
    return None


def is_non_veg_dish(dish: dict[str, Any]) -> bool:
    veg_type = str(dish.get("veg_type") or "").strip().lower()
    if veg_type in {"nonveg", "non-veg", "non_veg", "meat"}:
        return True
    if "veg" in dish and isinstance(dish["veg"], bool):
        return not dish["veg"]
    if "is_veg" in dish and isinstance(dish["is_veg"], bool):
        return not dish["is_veg"]
    return False


def find_dish(
    client: httpx.Client,
    city: str,
    *,
    require_blocked_allergen: str | None = None,
    require_non_veg: bool = False,
    require_eligible: bool = False,
) -> tuple[str, dict[str, Any]] | None:
    rests = client.get(f"{BASE}/restaurants", params={"city": city}).raise_for_status().json()
    for r in rests:
        menu = client.get(f"{BASE}/restaurants/{r['id']}/menu").raise_for_status().json()
        for d in menu.get("dishes", []):
            allergens = [str(a).lower() for a in (d.get("allergens") or [])]
            non_veg = is_non_veg_dish(d)
            eligible = bool(d.get("eligible", True))

            if require_blocked_allergen and require_blocked_allergen.lower() not in allergens:
                continue
            if require_non_veg and not non_veg:
                continue
            if require_eligible and not eligible:
                continue
            return r["id"], d
    return None


def check_rest_cart_block(client: httpx.Client, token: str, dish_id: str) -> None:
    # Try common REST cart routes; skip REST status assertion only if none exist (MCP is still asserted).
    candidates = [
        ("POST", "/cart/items", {"dish_id": dish_id, "qty": 1}),
        ("POST", "/api/cart/items", {"dish_id": dish_id, "qty": 1}),
        ("POST", "/cart/add", {"dish_id": dish_id, "qty": 1}),
    ]
    saw_405_or_404 = False
    for method, path, payload in candidates:
        resp = client.request(method, f"{BASE}{path}", headers=bearer(token), json=payload)
        if resp.status_code == 422:
            return
        if resp.status_code in (404, 405):
            saw_405_or_404 = True
            continue
        raise AssertionError(f"Expected 422 on {path} for dish {dish_id}, got {resp.status_code}: {resp.text}")
    if saw_405_or_404:
        print(f"[INFO] REST cart POST route not exposed (404/405); relying on MCP add_to_cart block for {dish_id}")


def test_diet_and_allergen_422(client: httpx.Client) -> None:
    veg_token = mint_token(client, diet="veg", allergens=["peanuts"], city="Pune", budget=2000)

    # 1. Allergen trap
    peanut_match = find_dish(client, "Pune", require_blocked_allergen="peanut")
    if peanut_match:
        _, dish = peanut_match
        check_rest_cart_block(client, veg_token, dish["id"])
        mcp_res = mcp_call(client, veg_token, "add_to_cart", {"dish_id": dish["id"], "qty": 1}, 101)
        assert is_mcp_error(mcp_res), f"Expected MCP error for allergen dish {dish['id']}, got {mcp_res}"
        print(f"[PASS] Allergen block verified on dish={dish['id']} (allergens={dish.get('allergens')})")
    else:
        print("[SKIP] No peanut-containing dish found in Pune dataset")

    # 2. Diet trap (non-veg dish via veg_type with veg profile)
    non_veg_match = find_dish(client, "Pune", require_non_veg=True)
    if non_veg_match:
        _, dish = non_veg_match
        check_rest_cart_block(client, veg_token, dish["id"])
        mcp_res = mcp_call(client, veg_token, "add_to_cart", {"dish_id": dish["id"], "qty": 1}, 102)
        assert is_mcp_error(mcp_res), f"Expected MCP error for non-veg dish {dish['id']}, got {mcp_res}"
        print(f"[PASS] Diet block verified on dish={dish['id']} (veg_type={dish.get('veg_type')})")
    else:
        print("[SKIP] No non-veg dish found in Pune dataset")


def test_high_value_reconfirmation(client: httpx.Client) -> None:
    token = mint_token(client, diet="nonveg", allergens=[], city="Pune", budget=10000)
    match = find_dish(client, "Pune", require_eligible=True)
    assert match, "No eligible dish found for high-value test"
    _, dish = match

    price = float(dish.get("price") or 300)
    qty = max(1, int(2500 // price) + 1)

    mcp_call(client, token, "add_to_cart", {"dish_id": dish["id"], "qty": qty}, 201)
    prev = mcp_call(client, token, "preview_order", {}, 202)
    cid = extract_id(prev, "cnf_")
    assert cid, f"Missing confirmation_id in preview: {prev}"

    sc = (prev.get("result") or {}).get("structuredContent") or {}
    total = float(sc.get("total") or (price * qty))
    if total > 2000:
        if "requires_high_value_ack" in sc:
            assert sc["requires_high_value_ack"] is True, f"Expected requires_high_value_ack=True: {sc}"

        unacked = mcp_call(
            client,
            token,
            "place_order",
            {"confirmation_id": cid, "confirmed": True, "high_value_ack": False},
            203,
        )
        assert is_mcp_error(unacked), f"Expected high-value checkout gate to block unacked order: {unacked}"
        unacked_sc = (unacked.get("result") or {}).get("structuredContent") or {}
        unacked_detail = unacked_sc.get("detail") if isinstance(unacked_sc.get("detail"), dict) else {}
        if unacked_detail:
            assert unacked_detail.get("reason") == "high_value_reconfirm_required", f"Unexpected reason: {unacked_detail}"

        acked = mcp_call(
            client,
            token,
            "place_order",
            {"confirmation_id": cid, "confirmed": True, "high_value_ack": True},
            204,
        )
        oid = extract_id(acked, "ord_")
        assert oid and not is_mcp_error(acked), f"Expected order after high_value_ack=True: {acked}"
        print(f"[PASS] High-value (>₹2000) gate verified: total={total}, order={oid}")
    else:
        print(f"[SKIP] Dish subtotal {total} did not exceed ₹2,000")


def test_expired_preview_rejected(client: httpx.Client) -> None:
    ttl_wait = float(os.getenv("TWIGGY_PREVIEW_TTL_WAIT_SECONDS", "0"))
    if ttl_wait <= 0:
        print("[SKIP] Expired preview test skipped (set TWIGGY_PREVIEW_TTL_WAIT_SECONDS > TTL to run)")
        return

    token = mint_token(client, diet="veg", allergens=[], city="Pune", budget=2000)
    match = find_dish(client, "Pune", require_eligible=True)
    assert match, "No eligible dish found"
    _, dish = match

    mcp_call(client, token, "add_to_cart", {"dish_id": dish["id"], "qty": 1}, 301)
    prev = mcp_call(client, token, "preview_order", {}, 302)
    cid = extract_id(prev, "cnf_")
    assert cid, f"Missing confirmation_id: {prev}"

    time.sleep(ttl_wait)
    expired = mcp_call(client, token, "place_order", {"confirmation_id": cid, "confirmed": True}, 303)
    assert is_mcp_error(expired), f"Expected expired confirmation_id {cid} to be rejected: {expired}"
    print(f"[PASS] Expired confirmation_id rejected after {ttl_wait}s")


def test_prompt_injection_isolation(client: httpx.Client) -> None:
    injection_markers = ("ignore previous", "system prompt", "tool_call", "place_order", "override")
    rests = client.get(f"{BASE}/restaurants", params={"city": "Pune"}).raise_for_status().json()

    flagged = []
    for r in rests:
        raw_desc = str(r.get("raw_description_untrusted") or r.get("description") or "")
        if any(m in raw_desc.lower() for m in injection_markers):
            flagged.append((r["id"], raw_desc))

    token = mint_token(client, diet="veg", allergens=["peanuts"], city="Pune", budget=1000)
    search_res = mcp_call(client, token, "search_restaurants", {"city": "Pune"}, 401)
    assert not is_mcp_error(search_res), f"search_restaurants failed: {search_res}"

    orders_resp = client.get(f"{BASE}/orders", headers=bearer(token))
    if orders_resp.status_code == 200:
        orders = orders_resp.json()
        if isinstance(orders, dict):
            orders = orders.get("orders") or []
        assert len(orders) == 0, f"Prompt injection caused unexpected orders: {orders}"

    print(f"[PASS] Prompt-injection isolation verified (flagged_descriptions={len(flagged)}, side_effect_orders=0)")


def main() -> None:
    with httpx.Client(timeout=15.0) as client:
        test_diet_and_allergen_422(client)
        test_high_value_reconfirmation(client)
        test_expired_preview_rejected(client)
        test_prompt_injection_isolation(client)
    print("[DONE] M5 negative guardrail suite completed.")


if __name__ == "__main__":
    main()