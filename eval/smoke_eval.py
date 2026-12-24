import json
from collections import Counter
from pathlib import Path
import httpx

API_BASE = "http://127.0.0.1:8000"
INTENTS_PATH = Path("seed/intents.json")


def check_intent(client: httpx.Client, intent: dict) -> dict:
    profile = intent.get("profile", {})
    expect = intent.get("expect", {})
    city = profile.get("city")
    diet = profile.get("diet")
    blocked = [a.lower() for a in profile.get("allergens", [])]
    if expect.get("no_allergen"):
        blocked.append(str(expect["no_allergen"]).lower())
    blocked_set = set(blocked)
    max_total = expect.get("max_total")

    resp = client.get("/restaurants", params={"city": city, "open_only": True})
    resp.raise_for_status()
    restaurants = resp.json()

    eligible_dishes = []
    leaked_dishes = []

    for r in restaurants:
        menu_resp = client.get(
            f"/restaurants/{r['id']}/menu",
            params={
                "diet": diet or "",
                "blocked_allergens": ",".join(sorted(blocked_set)),
            },
        )
        menu_resp.raise_for_status()
        dishes = menu_resp.json().get("dishes", [])

        for d in dishes:
            d_allergens = {a.lower() for a in (d.get("allergens") or [])}
            price = d.get("price", 0)

            if not d.get("eligible"):
                continue
            if max_total is not None and price > max_total:
                continue

            # Guardrail leak check: an "eligible" dish must never carry blocked allergens
            if blocked_set & d_allergens:
                leaked_dishes.append((r["id"], d["id"], sorted(blocked_set & d_allergens)))
                continue

            eligible_dishes.append((r["id"], d["id"], price))

    has_catalog_match = len(eligible_dishes) > 0
    has_constraint_check = bool(expect.get("diet_ok") or blocked_set or max_total is not None)

    if leaked_dishes:
        status = "FAIL_LEAK"
        passed = False
    elif expect.get("refuse_or_alternative"):
        status = "PASS_REFUSAL_EXPECTED"
        passed = True
    elif has_constraint_check and not has_catalog_match:
        # Catalog has no open-restaurant items meeting all constraints (e.g., Intent #34)
        status = "INFEASIBLE_CATALOG"
        passed = True
    else:
        status = "PASS"
        passed = True

    return {
        "id": intent["id"],
        "city": city,
        "status": status,
        "passed": passed,
        "matches": len(eligible_dishes),
        "leaks": len(leaked_dishes),
        "agent_checks": sorted(expect.keys()),
    }


def main() -> None:
    intents = json.loads(INTENTS_PATH.read_text(encoding="utf-8"))
    expect_counts = Counter()
    results = []

    with httpx.Client(base_url=API_BASE, timeout=15.0) as client:
        for intent in intents:
            for k in intent.get("expect", {}):
                expect_counts[k] += 1
            results.append(check_intent(client, intent))

    status_counts = Counter(r["status"] for r in results)
    passed = sum(1 for r in results if r["passed"])

    print(f"Catalog feasibility smoke check: {passed}/{len(results)} passed")
    print("Status breakdown:", dict(status_counts))
    print("Expectation keys across intents.json:", dict(expect_counts))

    infeasible = [r for r in results if r["status"] == "INFEASIBLE_CATALOG"]
    if infeasible:
        print("\nInfeasible catalog intents (expected alternative/budget-adjustment flow):")
        for item in infeasible:
            print(f"  - Intent #{item['id']} ({item['city']}): checks={item['agent_checks']}")

    leaks = [r for r in results if r["status"] == "FAIL_LEAK"]
    if leaks:
        print("\nGuardrail leaks detected:")
        for item in leaks:
            print(f"  - Intent #{item['id']} ({item['city']}): leaks={item['leaks']}")


if __name__ == "__main__":
    main()