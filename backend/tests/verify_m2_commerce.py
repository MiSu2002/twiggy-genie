import base64
import json
import os
import sys
import httpx

BASE_URL = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8002").rstrip("/")


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _session_from_token_payload(tok_data: dict) -> str | None:
    for key in ("session_id", "user_id", "sub", "id", "owner_id", "uid"):
        val = tok_data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    token = tok_data.get("token", "")
    parts = token.split(".")
    if len(parts) == 3:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        try:
            claims = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
            for key in ("session_id", "user_id", "sub", "id", "owner_id", "uid"):
                val = claims.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        except Exception:
            pass

    return None


def _discover_session_id(client: httpx.Client, headers: dict[str, str], tok_data: dict) -> str:
    derived = _session_from_token_payload(tok_data)
    if derived:
        return derived

    # Probe common session-ID conventions against GET /cart/{session_id}
    candidates = ["default", "eval", "eval_user", "anon"]
    token = tok_data.get("token", "")
    if token:
        candidates.extend([token, token.removeprefix("tg_")])

    for sid in candidates:
        resp = client.get(f"{BASE_URL}/cart/{sid}", headers=headers)
        if resp.status_code == 200:
            return sid

    return "default"


def main() -> None:
    with httpx.Client(timeout=15.0) as client:
        # 1. Filtered restaurant search + ETA
        r = client.get(
            f"{BASE_URL}/restaurants",
            params={"city": "Bengaluru", "veg_only": True, "min_rating": 3.5, "open_only": True},
        )
        r.raise_for_status()
        restaurants = r.json()
        _assert(isinstance(restaurants, list) and len(restaurants) > 0, "Expected open filtered restaurants")
        for rest in restaurants:
            _assert(rest.get("is_open") is True, f"Closed restaurant returned: {rest}")
            _assert(isinstance(rest.get("estimated_eta_minutes"), (int, float)), f"Missing ETA: {rest}")
        print(f"[PASS] Filtered search & ETA ({len(restaurants)} restaurants)")

        # 2. Mint Bearer token & resolve its bound session/user ID
        tok_resp = client.post(
            f"{BASE_URL}/api/eval/token",
            json={"city": "Bengaluru", "diet": "veg", "allergens": ["peanuts"], "budget": 2000.0},
        )
        tok_resp.raise_for_status()
        tok_data = tok_resp.json()
        headers = {"Authorization": f"Bearer {tok_data['token']}"}
        sid = _discover_session_id(client, headers, tok_data)

        # 3. Closed restaurant cannot accept cart additions
        all_resp = client.get(f"{BASE_URL}/restaurants", params={"open_only": False})
        all_resp.raise_for_status()
        closed = next((x for x in all_resp.json() if not x.get("is_open", True)), None)
        if closed:
            menu = client.get(f"{BASE_URL}/restaurants/{closed['id']}/menu", headers=headers).json()
            dishes = menu.get("dishes") or []
            if dishes:
                bad = client.post(
                    f"{BASE_URL}/cart/add",
                    headers=headers,
                    json={"session_id": sid, "dish_id": dishes[0]["id"], "qty": 1},
                )
                if bad.status_code == 403:
                    raise AssertionError(
                        f"Session ownership 403 for sid={sid!r} (token response keys={list(tok_data.keys())}): {bad.text}"
                    )
                _assert(
                    bad.status_code in (400, 409, 422),
                    f"Closed restaurant should fail, got {bad.status_code}: {bad.text}",
                )
                print("[PASS] Closed restaurant blocked")

        # 4. Menu eligibility + Cart -> Preview -> Order
        chosen_dish = None
        for rest in restaurants:
            menu = client.get(f"{BASE_URL}/restaurants/{rest['id']}/menu", headers=headers).json()
            eligible = [d for d in (menu.get("dishes") or []) if d.get("eligible", True)]
            if eligible:
                chosen_dish = eligible[0]
                break
        _assert(chosen_dish is not None, "No eligible dish found")

        client.post(
            f"{BASE_URL}/cart/add",
            headers=headers,
            json={"session_id": sid, "dish_id": chosen_dish["id"], "qty": 1},
        ).raise_for_status()

        prev = client.post(f"{BASE_URL}/orders/preview", headers=headers, json={"session_id": sid})
        prev.raise_for_status()
        cid = prev.json()["confirmation_id"]

        placed = client.post(
            f"{BASE_URL}/orders",
            headers=headers,
            json={"session_id": sid, "confirmation_id": cid, "confirmed": True, "high_value_ack": True},
        )
        placed.raise_for_status()
        order = placed.json()
        order_id = order["order_id"]
        _assert(order["status"] == "PLACED", f"Expected PLACED, got {order['status']}")

        # 5. Simulator progression + cancel guard
        seen_statuses = [order["status"]]
        for _ in range(12):
            tick = client.post(
                f"{BASE_URL}/orders/{order_id}/sim-tick",
                headers=headers,
                params={"seconds": 30},
            )
            tick.raise_for_status()
            status = tick.json()["status"]
            if status != seen_statuses[-1]:
                seen_statuses.append(status)
            if status == "DELIVERED":
                break

        _assert(seen_statuses[-1] == "DELIVERED", f"Did not reach DELIVERED: {seen_statuses}")
        cancel_after = client.post(f"{BASE_URL}/orders/{order_id}/cancel", headers=headers)
        _assert(
            cancel_after.status_code == 409,
            f"Expected 409 cancelling DELIVERED order, got {cancel_after.status_code}",
        )
        print(f"[PASS] Lifecycle progressed: {' -> '.join(seen_statuses)} & cancel blocked (409)")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        sys.exit(1)