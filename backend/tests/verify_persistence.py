import json
import os
import re
import httpx

BASE = os.getenv("TWIGGY_API_BASE", "http://127.0.0.1:8002")
PHASE = os.getenv("PHASE", "before")  # "before" | "after"
STATE_FILE = os.getenv("TWIGGY_STATE_FILE", "/tmp/twiggy_state.json")
META_FILE = f"{STATE_FILE}.meta"

ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def extract_id(payload: dict, prefix: str) -> str | None:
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


def assert_monotonic_stage(status_before: str, order_data: dict) -> None:
    status_after = order_data.get("status")
    assert status_after in ORDER_STAGES, f"Unexpected order status: {status_after}"
    idx_before = ORDER_STAGES.index(status_before)
    idx_after = ORDER_STAGES.index(status_after)
    assert idx_after >= idx_before, (
        f"Order status regressed across restart: {status_before} -> {status_after}"
    )
    assert float(order_data.get("sim_elapsed_seconds") or 0) >= 20.0


def main() -> None:
    with httpx.Client(timeout=15.0) as client:
        if PHASE == "before":
            token = (
                client.post(
                    f"{BASE}/api/eval/token",
                    json={"diet": "veg", "allergens": ["peanuts"], "city": "Pune", "budget": 1000},
                )
                .raise_for_status()
                .json()["token"]
            )

            # Pick an eligible dish in Pune
            rests = (
                client.get(f"{BASE}/restaurants", params={"city": "Pune", "open_only": True})
                .raise_for_status()
                .json()
            )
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
            assert dish_id, "No eligible dish found"

            def mcp_call(name: str, args: dict, req_id: int) -> dict:
                r = client.post(
                    f"{BASE}/mcp",
                    headers={"Accept": "application/json, text/event-stream", **auth(token)},
                    json={
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    },
                )
                r.raise_for_status()
                return r.json()

            mcp_call("add_to_cart", {"dish_id": dish_id, "qty": 1}, 1)
            prev = mcp_call("preview_order", {}, 2)
            cid = extract_id(prev, "cnf_")
            assert cid, f"Missing confirmation_id: {prev}"

            placed = mcp_call("place_order", {"confirmation_id": cid, "confirmed": True}, 3)
            oid = extract_id(placed, "ord_")
            assert oid, f"Missing order_id: {placed}"

            # Advance simulation clock & persist
            ticked = client.post(
                f"{BASE}/orders/{oid}/sim-tick",
                params={"seconds": 20},
                headers=auth(token),
            )
            ticked.raise_for_status()
            status_before = ticked.json()["status"]

            with open(META_FILE, "w", encoding="utf-8") as f:
                f.write(f"{token}\n{cid}\n{oid}\n{status_before}\n")
            print(f"[BEFORE] order={oid} cid={cid} status={status_before}")
        else:
            with open(META_FILE, "r", encoding="utf-8") as f:
                token, cid, oid, status_before = [line.strip() for line in f.read().splitlines()[:4]]

            # 1. Verify disk snapshot survived restart
            assert os.path.exists(STATE_FILE), f"Missing snapshot file: {STATE_FILE}"
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                snap = json.load(f)

            order_snap = (snap.get("orders") or {}).get(oid)
            assert order_snap, f"Order {oid} missing from snapshot"
            assert_monotonic_stage(status_before, order_snap)

            preview_snap = (snap.get("previews") or {}).get(cid)
            assert preview_snap, f"Preview {cid} missing from snapshot"
            assert preview_snap.get("used") is True, "Consumed confirmation_id was not persisted as used"

            session_id = order_snap.get("session_id")
            assert (snap.get("carts") or {}).get(session_id, []) == [], "Cart was not cleared after order"

            # 2. Try live HTTP checks only if the old bearer token survived restart
            order_resp = client.get(f"{BASE}/orders/{oid}", headers=auth(token))
            if order_resp.status_code == 401:
                print(
                    f"[AFTER-DISK] Snapshot verified (order={oid}, before={status_before}, "
                    f"after={order_snap['status']}, preview_used=True); live HTTP check skipped "
                    f"because auth tokens are in-memory across restarts."
                )
                return

            order_resp.raise_for_status()
            order_data = order_resp.json()
            assert_monotonic_stage(status_before, order_data)

            reuse_resp = client.post(
                f"{BASE}/orders",
                headers=auth(token),
                json={"session_id": order_data["session_id"], "confirmation_id": cid, "confirmed": True},
            )
            assert reuse_resp.status_code == 409, (
                f"Expected 409 on reused preview, got {reuse_resp.status_code}: {reuse_resp.text}"
            )
            print(
                f"[AFTER] Persistence verified: order={oid} before={status_before} "
                f"after={order_data['status']} reuse=409"
            )


if __name__ == "__main__":
    main()