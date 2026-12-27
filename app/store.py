import json
import math
from pathlib import Path

SEED_DIR = Path("seed")

_ALLERGEN_ALIASES = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "eggs": "egg",
    "dairy_products": "dairy",
    "soya": "soy",
    "soybeans": "soy",
}


def normalize_allergen(value: str) -> str:
    cleaned = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in _ALLERGEN_ALIASES:
        return _ALLERGEN_ALIASES[cleaned]
    if cleaned.endswith("ies") and len(cleaned) > 4:
        return cleaned[:-3] + "y"
    if cleaned.endswith("s") and len(cleaned) > 3 and not cleaned.endswith("ss"):
        return cleaned[:-1]
    return cleaned


def normalize_allergens(values) -> list[str]:
    if not values:
        return []
    return sorted({normalize_allergen(v) for v in values if str(v).strip()})


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class CatalogStore:
    def __init__(self, seed_dir: Path = SEED_DIR):
        restaurants = json.loads((seed_dir / "restaurants.json").read_text(encoding="utf-8"))
        dishes = json.loads((seed_dir / "dishes.json").read_text(encoding="utf-8"))
        self.intents = json.loads((seed_dir / "intents.json").read_text(encoding="utf-8"))

        self.restaurants = {r["id"]: r for r in restaurants}
        self.dishes = {d["id"]: d for d in dishes}
        self.menus: dict[str, list[dict]] = {r_id: [] for r_id in self.restaurants}
        for d in dishes:
            self.menus.setdefault(d["restaurant_id"], []).append(d)

        self.carts: dict[str, list[dict]] = {}

    def eta_minutes(self, restaurant: dict, user_lat: float, user_lng: float, prep_minutes: int) -> int:
        dist_km = haversine_km(restaurant["lat"], restaurant["lng"], user_lat, user_lng)
        travel_minutes = math.ceil((dist_km / 20.0) * 60.0)
        return int(prep_minutes) + travel_minutes