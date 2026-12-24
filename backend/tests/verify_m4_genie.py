import os
import re
import sys
import httpx

BASE_URL = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8002").rstrip("/")


def post_turn(client: httpx.Client, headers: dict[str, str], message: str) -> dict:
    resp = client.post(f"{BASE_URL}/api/genie/turn", headers=headers, json={"message": message})
    resp.raise_for_status()
    return resp.json()


def assert_true(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _extract_first_option(message: str) -> str | None:
    """Pull the first dish option out of a 'found a few options (...)' or 'prefer: ...?' reply."""
    paren_match = re.search(r"\(([^)]+)\)", message)
    if paren_match:
        first = paren_match.group(1).split(",")[0].strip()
        if first:
            return first

    colon_match = re.search(r":\s*([^?]+)\?", message)
    if colon_match:
        first = colon_match.group(1).split(",")[0].strip()
        if first:
            return first

    return None


def resolve_until_action(
    client: httpx.Client,
    headers: dict[str, str],
    resp: dict,
    *,
    allowed_actions: set[str],
    fallback_reply: str,
    max_clarify_turns: int = 3,
) -> dict:
    turns = 0
    cur = resp
    while cur.get("action") == "clarify" and "clarify" not in allowed_actions and turns < max_clarify_turns:
        pick = _extract_first_option(cur.get("message") or "") or fallback_reply
        cur = post_turn(client, headers, pick)
        turns += 1
    assert_true(cur.get("action") in allowed_actions, f"Expected {allowed_actions}, got {cur}")
    return cur


def main() -> None:
    with httpx.Client(timeout=20.0) as client:
        # 1. Create eval token (veg + peanuts block, ₹2,500 budget so we can test high-value gate)
        tok_resp = client.post(
            f"{BASE_URL}/api/eval/token",
            json={
                "diet": "veg",
                "allergens": ["peanuts"],
                "city": "Pune",
                "budget": 2500.0,
            },
        )
        tok_resp.raise_for_status()
        token = tok_resp.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Reset any prior agent state
        client.post(f"{BASE_URL}/api/genie/reset", headers=headers)

        # 2. Ambiguous request -> must ask 1 clarifying question and NOT place an order
        r = post_turn(client, headers, "order food")
        assert_true(r.get("action") == "clarify", f"Expected clarify, got {r}")
        assert_true("order" not in r, f"Unexpected order on clarify turn: {r}")
        print("[PASS] Ambiguous request asks clarifying question")

        # 3. Initial dish order -> resolve clarification dynamically & wait for preview
        r = post_turn(client, headers, "order paneer in Pune")
        r = resolve_until_action(
            client,
            headers,
            r,
            allowed_actions={"preview"},
            fallback_reply="paneer tikka",
        )
        assert_true(r.get("awaiting_confirmation") is True, "Must wait for confirmation")
        initial_conf_id = r.get("pending_confirmation_id")
        assert_true(bool(initial_conf_id), "Missing confirmation_id")
        print("[PASS] Initial order returns preview and awaits confirmation")

        # 4. Multi-turn quantity adjustment ("make it two") -> refreshes preview & rotates confirmation_id
        r = post_turn(client, headers, "make it two")
        assert_true(r.get("action") == "preview", f"Expected preview after qty edit, got {r}")
        assert_true(r.get("awaiting_confirmation") is True, "Must still await confirmation")
        assert_true(r.get("pending_confirmation_id") != initial_conf_id, "Qty edit should rotate confirmation_id")
        items = r.get("cart") or []
        assert_true(any(int(i.get("qty", 0)) == 2 for i in items), f"Expected qty=2 in cart: {items}")
        print("[PASS] Multi-turn 'make it two' updates cart and re-previews")

        # 5. Swap turn -> replaces dish & respects diet/allergen guardrails
        pre_swap_conf_id = r.get("pending_confirmation_id")
        r = post_turn(client, headers, "swap the paneer for something less spicy")
        r = resolve_until_action(
            client,
            headers,
            r,
            allowed_actions={"preview", "blocked"},
            fallback_reply="dal",
        )
        if r.get("action") == "preview":
            assert_true(r.get("awaiting_confirmation") is True, "Swap must re-gate on confirmation")
            assert_true(r.get("pending_confirmation_id") != pre_swap_conf_id, "Swap should rotate confirmation_id")
        print(f"[PASS] Swap turn handled cleanly (action={r.get('action')})")

        # 6. Cancel pending preview ("no") -> must NOT place order
        if r.get("awaiting_confirmation"):
            r = post_turn(client, headers, "no")
            assert_true(r.get("action") == "cancelled", f"Expected cancelled, got {r}")
            assert_true("order" not in r, "Order should not be placed on 'no'")
            print("[PASS] 'no' cancels preview without ordering")

        # 7. Re-add, preview, and confirm ("yes") -> places order (or asks high-value ack if > ₹2,000)
        r = post_turn(client, headers, "order paneer in Pune")
        r = resolve_until_action(
            client,
            headers,
            r,
            allowed_actions={"preview"},
            fallback_reply="paneer tikka",
        )

        r = post_turn(client, headers, "yes")
        if r.get("action") == "needs_high_value_ack":
            r = post_turn(client, headers, "yes, high value confirmed")
        assert_true(r.get("action") == "ordered", f"Expected ordered, got {r}")
        order_id = r["order"]["order_id"]
        print(f"[PASS] Confirmed order placed: {order_id}")

        # 8. Track & cancel order via Genie
        r = post_turn(client, headers, f"track {order_id}")
        assert_true(r.get("action") == "track_order", f"Expected track_order, got {r}")
        r = post_turn(client, headers, f"cancel {order_id}")
        assert_true(r.get("action") == "cancel_order", f"Expected cancel_order, got {r}")
        print(f"[PASS] Tracked and cancelled {order_id}")

    print("[DONE] M4 Genie agent verification completed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        sys.exit(1)