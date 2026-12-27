from datetime import datetime, timezone
from typing import Any

HIGH_VALUE_THRESHOLD_INR = 2000.0

_ALLERGEN_ALIASES: dict[str, str] = {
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


def normalize_allergen(value: Any) -> str:
    cleaned = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not cleaned:
        return ""
    if cleaned in _ALLERGEN_ALIASES:
        return _ALLERGEN_ALIASES[cleaned]
    if cleaned.endswith("ies") and len(cleaned) > 4:
        return cleaned[:-3] + "y"
    if cleaned.endswith("s") and len(cleaned) > 3 and not cleaned.endswith("ss"):
        return cleaned[:-1]
    return cleaned


def _normalize_allergen_set(values: list[str] | set[str] | tuple[str, ...] | None) -> set[str]:
    if not values:
        return set()
    return {norm for v in values if (norm := normalize_allergen(v))}


def _parse_expires_at(expires_at: Any) -> datetime | None:
    if isinstance(expires_at, datetime):
        return expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
    if isinstance(expires_at, str) and expires_at.strip():
        dt = datetime.fromisoformat(expires_at)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def dish_matches_constraints(
    dish: dict,
    diet: str | None = None,
    blocked_allergens: list[str] | set[str] | None = None,
    max_price: float | None = None,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    blocked = _normalize_allergen_set(blocked_allergens)
    dish_allergens = _normalize_allergen_set(dish.get("allergens"))

    overlap = sorted(blocked & dish_allergens)
    if overlap:
        reasons.append(f"allergen:{','.join(overlap)}")

    veg_type = str(dish.get("veg_type") or "").strip().lower().replace("-", "_")
    diet_norm = (diet or "").strip().lower()

    if diet_norm in {"veg", "vegetarian"}:
        if veg_type != "veg":
            reasons.append("diet:nonveg_excluded")
        if "egg" in dish_allergens or veg_type in {"egg", "eggetarian"}:
            reasons.append("diet:egg_excluded")
    elif diet_norm == "jain":
        if veg_type != "veg" or not dish.get("jain_friendly"):
            reasons.append("diet:not_jain_friendly")
        if "egg" in dish_allergens:
            reasons.append("diet:egg_excluded")
    elif diet_norm in {"eggetarian", "egg"}:
        if veg_type in {"nonveg", "non_veg", "meat", "poultry", "seafood"}:
            reasons.append("diet:nonveg_excluded")

    if max_price is not None and float(dish.get("price", 0) or 0) > max_price:
        reasons.append("price:exceeds_max")

    return len(reasons) == 0, reasons


def checkout_gate(
    cart_items: list[dict],
    confirmed: bool,
    budget: float | None = None,
    *,
    confirmation_id: str | None = None,
    preview: dict[str, Any] | None = None,
    session_id: str | None = None,
    owner_id: str | None = None,
    cart_hash: str | None = None,
    high_value_ack: bool = False,
) -> dict:
    total = round(sum(float(item["price"]) * int(item["qty"]) for item in cart_items), 2)
    requires_reconfirm_high_value = total > HIGH_VALUE_THRESHOLD_INR

    # Server-issued preview confirmation gate (M3)
    if not confirmation_id or not preview:
        return {
            "allowed": False,
            "status_code": 409,
            "reason": "confirmation_id_required",
            "total": total,
            "requires_reconfirm_high_value": requires_reconfirm_high_value,
        }
    if session_id and preview.get("session_id") != session_id:
        return {
            "allowed": False,
            "status_code": 403,
            "reason": "confirmation_session_mismatch",
            "total": total,
        }
    if owner_id and preview.get("owner_id") and preview.get("owner_id") != owner_id:
        return {
            "allowed": False,
            "status_code": 403,
            "reason": "confirmation_owner_mismatch",
            "total": total,
        }
    if preview.get("used"):
        return {
            "allowed": False,
            "status_code": 409,
            "reason": "confirmation_already_used",
            "total": total,
        }
    expires_dt = _parse_expires_at(preview.get("expires_at"))
    if expires_dt is not None and datetime.now(timezone.utc) > expires_dt:
        return {
            "allowed": False,
            "status_code": 410,
            "reason": "confirmation_expired",
            "total": total,
        }
    if cart_hash and preview.get("cart_hash") != cart_hash:
        return {
            "allowed": False,
            "status_code": 409,
            "reason": "cart_modified_since_preview",
            "total": total,
        }

    # Explicit confirmation + > ₹2,000 re-confirmation gate (M4 / M5)
    if not confirmed:
        return {
            "allowed": False,
            "status_code": 409,
            "reason": "confirmation_required",
            "total": total,
            "requires_reconfirm_high_value": requires_reconfirm_high_value,
        }
    if requires_reconfirm_high_value and not high_value_ack:
        return {
            "allowed": False,
            "status_code": 428,
            "reason": "high_value_reconfirm_required",
            "total": total,
            "requires_reconfirm_high_value": True,
        }
    if budget is not None and total > budget and requires_reconfirm_high_value and not high_value_ack:
        return {
            "allowed": False,
            "status_code": 428,
            "reason": "high_value_and_budget_reconfirm_required",
            "total": total,
        }

    return {
        "allowed": True,
        "total": total,
        "budget_exceeded": budget is not None and total > budget,
        "requires_reconfirm_high_value": requires_reconfirm_high_value,
    }


class CommerceEngine:
    """Thin adapter for MCP servers that delegate directly to engine methods."""

    def __init__(self, add_to_cart_fn, get_cart_fn, create_preview_fn, place_order_fn, track_order_fn, cancel_order_fn, search_restaurants_fn, get_menu_fn):
        self._add_to_cart = add_to_cart_fn
        self._get_cart = get_cart_fn
        self._create_preview = create_preview_fn
        self._place_order = place_order_fn
        self._track_order = track_order_fn
        self._cancel_order = cancel_order_fn
        self._search_restaurants = search_restaurants_fn
        self._get_menu = get_menu_fn

    def search_restaurants(self, **kwargs):
        return self._search_restaurants(**kwargs)

    def get_menu(self, restaurant_id: str, user: dict[str, Any]):
        return self._get_menu(restaurant_id, user)

    def add_to_cart(self, user: dict[str, Any], dish_id: str, qty: int = 1):
        return self._add_to_cart(user, dish_id=dish_id, qty=qty)

    def get_cart(self, user_id: str):
        return self._get_cart(user_id)

    def create_preview(self, user: dict[str, Any]):
        return self._create_preview(user)

    def place_order(self, user: dict[str, Any], confirmation_id: str, confirmed: bool = False, high_value_ack: bool = False):
        return self._place_order(user=user, confirmation_id=confirmation_id, confirmed=confirmed, high_value_ack=high_value_ack)

    def track_order(self, user_id: str, order_id: str):
        return self._track_order(user_id, order_id)

    def cancel_order(self, user_id: str, order_id: str):
        return self._cancel_order(user_id, order_id)