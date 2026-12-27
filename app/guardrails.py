from __future__ import annotations

from dataclasses import dataclass
from typing import Any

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
    "soybeans": "soy",
    "soya": "soy",
}


def normalize_allergen(value: str) -> str:
    cleaned = value.strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in _ALLERGEN_ALIASES:
        return _ALLERGEN_ALIASES[cleaned]
    if cleaned.endswith("ies") and len(cleaned) > 4:
        return cleaned[:-3] + "y"
    if cleaned.endswith("s") and len(cleaned) > 3 and not cleaned.endswith("ss"):
        return cleaned[:-1]
    return cleaned


def normalize_allergens(values: list[str] | tuple[str, ...] | set[str] | None) -> set[str]:
    if not values:
        return set()
    return {normalize_allergen(v) for v in values if str(v).strip()}


def is_non_veg_dish(dish: dict[str, Any]) -> bool:
    veg_type = str(dish.get("veg_type") or "").strip().lower().replace("-", "_")
    if veg_type in {"nonveg", "non_veg", "meat", "poultry", "seafood"}:
        return True
    if "veg" in dish and isinstance(dish["veg"], bool):
        return not dish["veg"]
    if "is_veg" in dish and isinstance(dish["is_veg"], bool):
        return not dish["is_veg"]
    return False


def is_egg_dish(dish: dict[str, Any]) -> bool:
    veg_type = str(dish.get("veg_type") or "").strip().lower().replace("-", "_")
    if veg_type in {"egg", "eggetarian"}:
        return True
    return "egg" in normalize_allergens(dish.get("allergens"))


@dataclass(frozen=True)
class GuardrailViolation(Exception):
    reason: str
    message: str
    status_code: int = 422
    details: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": self.status_code,
            "detail": {
                "allowed": False,
                "status_code": self.status_code,
                "reason": self.reason,
                "message": self.message,
                **(self.details or {}),
            },
        }


def enforce_dish_guardrails(user_profile: dict[str, Any], dish: dict[str, Any]) -> None:
    user_allergens = normalize_allergens(user_profile.get("allergens"))
    dish_allergens = normalize_allergens(dish.get("allergens"))
    matched_allergens = sorted(user_allergens & dish_allergens)
    if matched_allergens:
        raise GuardrailViolation(
            reason="allergen_violation",
            message=f"Dish '{dish.get('name', dish.get('id'))}' contains blocked allergen(s): {', '.join(matched_allergens)}",
            details={
                "dish_id": dish.get("id"),
                "matched_allergens": matched_allergens,
            },
        )

    diet = str(user_profile.get("diet") or "nonveg").strip().lower()
    non_veg = is_non_veg_dish(dish)
    egg = is_egg_dish(dish)

    if diet in {"veg", "vegetarian", "jain"} and non_veg:
        raise GuardrailViolation(
            reason="diet_violation",
            message=f"Dish '{dish.get('name', dish.get('id'))}' is non-veg, which violates '{diet}' diet",
            details={"dish_id": dish.get("id"), "diet": diet, "veg_type": dish.get("veg_type")},
        )

    if diet == "jain" and (egg or not bool(dish.get("jain_friendly", False))):
        raise GuardrailViolation(
            reason="jain_diet_violation",
            message=f"Dish '{dish.get('name', dish.get('id'))}' is not Jain-friendly",
            details={"dish_id": dish.get("id"), "diet": diet},
        )

    if diet == "veg" and egg:
        raise GuardrailViolation(
            reason="egg_diet_violation",
            message=f"Dish '{dish.get('name', dish.get('id'))}' contains egg, which violates 'veg' diet",
            details={"dish_id": dish.get("id"), "diet": diet},
        )