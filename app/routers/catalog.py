from fastapi import APIRouter, HTTPException, Query

from app.rules import dish_matches_constraints
from app.state import eta_minutes, state_lock, store
from app.store import normalize_allergens

router = APIRouter(tags=["catalog"])


@router.get("/restaurants")
def list_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: float | None = Query(default=None, ge=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    open_only: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
):
    with state_lock:
        rows = list(store.restaurants.values())
        if city:
            rows = [r for r in rows if str(r.get("city", "")).lower() == city.lower()]
        if open_only:
            rows = [r for r in rows if bool(r.get("is_open", True))]
        if cuisine:
            rows = [r for r in rows if cuisine.lower() in str(r.get("cuisine", "")).lower()]
        if min_rating is not None:
            rows = [r for r in rows if float(r.get("rating") or 0) >= min_rating]

        out = []
        for r in rows:
            menu = store.menus.get(r["id"], [])
            if veg_only and not any(str(d.get("veg_type", "")).lower() == "veg" for d in menu):
                continue
            if max_price is not None and menu and min(float(d.get("price") or 0) for d in menu) > max_price:
                continue
            out.append(
                {k: v for k, v in r.items() if k != "description"}
                | {
                    "is_open": bool(r.get("is_open", True)),
                    "raw_description_untrusted": r.get("description", ""),
                    "estimated_eta_minutes": eta_minutes(r, r["id"]),
                }
            )
            if len(out) >= limit:
                break
        return out


@router.get("/restaurants/{restaurant_id}/menu")
def get_menu_endpoint(
    restaurant_id: str,
    diet: str | None = None,
    blocked_allergens: str = "",
):
    with state_lock:
        rest = store.restaurants.get(restaurant_id)
        if not rest:
            raise HTTPException(status_code=404, detail="Restaurant not found")
        blocked = normalize_allergens([x for x in blocked_allergens.split(",") if x.strip()])
        menu = []
        for d in store.menus.get(restaurant_id, []):
            ok, reasons = dish_matches_constraints(d, diet=diet, blocked_allergens=blocked)
            menu.append(d | {"eligible": ok, "exclusion_reasons": reasons})
        return {
            "restaurant_id": restaurant_id,
            "is_open": bool(rest.get("is_open", True)),
            "dishes": menu,
        }