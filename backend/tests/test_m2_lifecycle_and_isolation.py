import os
import httpx
import pytest

BASE_URL = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8002").rstrip("/")


def _mint_user(client: httpx.Client, *, city: str = "Bengaluru", diet: str = "veg") -> tuple[dict[str, str], str]:
    resp = client.post(
        f"{BASE_URL}/api/eval/token",
        json={"city": city, "diet": diet, "allergens": ["peanuts"], "budget": 2000.0},
    )
    resp.raise_for_status()
    data = resp.json()
    headers = {"Authorization": f"Bearer {data['token']}"}
    session_id = data.get("session_id") or data.get("user_id")
    assert session_id, f"Expected session_id/user_id in eval token response: {data}"
    return headers, session_id


def _find_eligible_dish(client: httpx.Client, headers: dict[str, str], city: str = "Bengaluru") -> str:
    r = client.get(
        f"{BASE_URL}/restaurants",
        params={"city": city, "veg_only": True, "open_only": True},
    )
    r.raise_for_status()
    for rest in r.json():
        menu_resp = client.get(f"{BASE_URL}/restaurants/{rest['id']}/menu", headers=headers)
        menu_resp.raise_for_status()
        for dish in menu_resp.json().get("dishes") or []:
            if dish.get("eligible", True):
                return dish["id"]
    pytest.skip("No eligible dish available for lifecycle test")


def _place_order(client: httpx.Client, headers: dict[str, str], session_id: str, dish_id: str) -> str:
    client.post(
        f"{BASE_URL}/cart/add",
        headers=headers,
        json={"session_id": session_id, "dish_id": dish_id, "qty": 1},
    ).raise_for_status()

    prev = client.post(f"{BASE_URL}/orders/preview", headers=headers, json={"session_id": session_id})
    prev.raise_for_status()
    cid = prev.json()["confirmation_id"]

    placed = client.post(
        f"{BASE_URL}/orders",
        headers=headers,
        json={
            "session_id": session_id,
            "confirmation_id": cid,
            "confirmed": True,
            "high_value_ack": True,
        },
    )
    placed.raise_for_status()
    body = placed.json()
    assert body["status"] == "PLACED"
    return body["order_id"]


def test_sim_tick_hits_all_lifecycle_stages():
    with httpx.Client(timeout=15.0) as client:
        headers, sid = _mint_user(client)
        dish_id = _find_eligible_dish(client, headers)
        order_id = _place_order(client, headers, sid, dish_id)

        # Cumulative offsets: 0 -> 8 -> 18 -> 30 -> 45
        steps = [
            (8.0, "ACCEPTED"),
            (10.0, "PREPARING"),
            (12.0, "OUT_FOR_DELIVERY"),
            (15.0, "DELIVERED"),
        ]
        for delta_sec, expected_status in steps:
            tick = client.post(
                f"{BASE_URL}/orders/{order_id}/sim-tick",
                headers=headers,
                params={"seconds": delta_sec},
            )
            tick.raise_for_status()
            assert tick.json()["status"] == expected_status

        cancel_after = client.post(f"{BASE_URL}/orders/{order_id}/cancel", headers=headers)
        assert cancel_after.status_code == 409


def test_cross_user_403_isolation():
    with httpx.Client(timeout=15.0) as client:
        headers_a, sid_a = _mint_user(client)
        headers_b, _ = _mint_user(client)
        dish_id = _find_eligible_dish(client, headers_a)
        order_id = _place_order(client, headers_a, sid_a, dish_id)

        # Cart isolation
        assert client.get(f"{BASE_URL}/cart/{sid_a}", headers=headers_b).status_code == 403
        assert (
            client.post(
                f"{BASE_URL}/cart/add",
                headers=headers_b,
                json={"session_id": sid_a, "dish_id": dish_id, "qty": 1},
            ).status_code
            == 403
        )

        # Order tracking, sim-tick, and cancel isolation
        assert client.get(f"{BASE_URL}/orders/{order_id}", headers=headers_b).status_code == 403
        assert (
            client.post(f"{BASE_URL}/orders/{order_id}/sim-tick", headers=headers_b, params={"seconds": 8}).status_code
            == 403
        )
        assert client.post(f"{BASE_URL}/orders/{order_id}/cancel", headers=headers_b).status_code == 403