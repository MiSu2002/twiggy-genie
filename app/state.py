import hashlib
import hmac
import json
import math
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.rules import checkout_gate, dish_matches_constraints
from app.store import CatalogStore, normalize_allergens

ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
STAGE_OFFSETS_SEC = [0, 8, 18, 30, 45]
PREVIEW_TTL_SECONDS = int(os.getenv("TWIGGY_PREVIEW_TTL_SECONDS", "900"))
HIGH_VALUE_THRESHOLD = 2000.0
VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}

REQUIRE_REST_AUTH = os.getenv("TWIGGY_REQUIRE_REST_AUTH", "0").strip().lower() in {"1", "true", "yes"}
STATE_FILE = os.getenv("TWIGGY_STATE_FILE", "").strip()

state_lock = threading.RLock()


# --- Auth & Eval Models ---
class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str = ""
    address: str = ""
    city: str = "Bengaluru"
    diet: str = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    budget: float = 500.0


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: float | None = None


class EvalTokenRequest(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: float = 500.0
    address: str = ""


class CartAddRequest(BaseModel):
    session_id: str | None = None
    dish_id: str
    qty: int = Field(default=1, ge=1, le=50)
    diet: str | None = None
    blocked_allergens: list[str] = []


class PreviewRequest(BaseModel):
    session_id: str
    budget: float | None = None


class OrderRequest(BaseModel):
    session_id: str
    confirmation_id: str | None = None
    confirmed: bool = False
    high_value_ack: bool = False
    budget: float | None = None


def _hash_pw(password: str, salt: str) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return f"{salt}${digest.hex()}"


def _verify_pw(password: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(_hash_pw(password, salt).split("$", 1)[1], expected)


def _to_utc_datetime(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


class AuthManager:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.by_email: dict[str, str] = {}
        self.tokens: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _normalize_profile(
        diet: str | None,
        allergens: list[str] | None,
        city: str | None,
        budget: float | None,
    ) -> dict[str, Any]:
        diet_norm = (diet or "nonveg").strip().lower()
        if diet_norm not in VALID_DIETS:
            raise HTTPException(status_code=422, detail=f"Unsupported diet: {diet}")
        return {
            "diet": diet_norm,
            "allergens": normalize_allergens(allergens),
            "city": (city or "Bengaluru").strip(),
            "budget": float(budget if budget is not None else 500.0),
        }

    def _issue(self, user_id: str) -> str:
        token = f"tg_{secrets.token_urlsafe(24)}"
        self.tokens[token] = {
            "user_id": user_id,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=24),
        }
        return token

    def signup(self, req: SignupRequest) -> dict[str, Any]:
        email = req.email.strip().lower()
        with state_lock:
            if email in self.by_email:
                raise HTTPException(status_code=409, detail="Email already registered")
            profile = self._normalize_profile(req.diet, req.allergens, req.city, req.budget)
            uid = f"usr_{secrets.token_hex(8)}"
            user = {
                "id": uid,
                "email": email,
                "name": req.name.strip() or email.split("@")[0],
                "address": req.address.strip() or f"{profile['city']} Central",
                "pw": _hash_pw(req.password, secrets.token_hex(8)),
                **profile,
            }
            self.users[uid] = user
            self.by_email[email] = uid
            token = self._issue(uid)
            save_snapshot()
            return {"user_id": uid, "token": token, "profile": self._public(user)}

    def login(self, req: LoginRequest) -> dict[str, Any]:
        with state_lock:
            uid = self.by_email.get(req.email.strip().lower())
            user = self.users.get(uid or "")
            if not user or not _verify_pw(req.password, user["pw"]):
                raise HTTPException(status_code=401, detail="Invalid credentials")
            token = self._issue(uid)
            save_snapshot()
            return {"user_id": uid, "token": token, "profile": self._public(user)}

    def update_profile(self, user_id: str, req: ProfileUpdateRequest) -> dict[str, Any]:
        with state_lock:
            user = self.users.get(user_id)
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            profile = self._normalize_profile(
                req.diet if req.diet is not None else user.get("diet"),
                req.allergens if req.allergens is not None else user.get("allergens"),
                req.city if req.city is not None else user.get("city"),
                req.budget if req.budget is not None else user.get("budget"),
            )
            user.update(profile)
            if req.name is not None and req.name.strip():
                user["name"] = req.name.strip()
            if req.address is not None and req.address.strip():
                user["address"] = req.address.strip()
            elif req.city is not None and not str(user.get("address") or "").strip():
                user["address"] = f"{profile['city']} Central"
            save_snapshot()
            return {"user_id": user_id, "profile": self._public(user)}

    def create_eval_token(self, req: EvalTokenRequest) -> dict[str, str]:
        with state_lock:
            profile = self._normalize_profile(req.diet, req.allergens, req.city, req.budget)
            uid = f"eval_{secrets.token_hex(8)}"
            while uid in self.users:
                uid = f"eval_{secrets.token_hex(8)}"
            self.users[uid] = {
                "id": uid,
                "email": f"{uid}@eval.twiggy.local",
                "name": "Eval User",
                "address": req.address.strip() or f"{profile['city']} Eval Hub",
                "pw": "",
                "is_eval": True,
                **profile,
            }
            token = self._issue(uid)
            save_snapshot()
            return {"token": token, "user_id": uid, "session_id": uid}

    def resolve_bearer(self, authorization: str | None) -> dict[str, Any]:
        if not authorization:
            raise HTTPException(status_code=401, detail="Missing Authorization header")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(status_code=401, detail="Expected Bearer token")
        tok = token.strip()
        with state_lock:
            rec = self.tokens.get(tok)
            expires_at = _to_utc_datetime(rec.get("expires_at")) if rec else None
            if not rec or expires_at is None or datetime.now(timezone.utc) > expires_at:
                self.tokens.pop(tok, None)
                raise HTTPException(status_code=401, detail="Invalid or expired bearer token")
            user_rec = self.users.get(rec["user_id"])
            if not user_rec:
                raise HTTPException(status_code=401, detail="User not found")
            user = dict(user_rec)
            user["allergens"] = normalize_allergens(user.get("allergens"))
            return user

    @staticmethod
    def _public(user: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in user.items() if k != "pw"}
        out["allergens"] = normalize_allergens(user.get("allergens"))
        return out


auth = AuthManager()


def get_current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    return auth.resolve_bearer(authorization)


def get_optional_user(authorization: str | None = Header(default=None)) -> dict[str, Any] | None:
    if not authorization:
        if REQUIRE_REST_AUTH:
            raise HTTPException(status_code=401, detail="Missing Authorization header")
        return None
    return auth.resolve_bearer(authorization)


# --- Commerce State ---
store = CatalogStore()
carts: dict[str, list[dict[str, Any]]] = {}
previews: dict[str, dict[str, Any]] = {}
orders: dict[str, dict[str, Any]] = {}


def save_snapshot() -> None:
    if not STATE_FILE:
        return
    with state_lock:
        parent = os.path.dirname(os.path.abspath(STATE_FILE))
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {
            "auth": {
                "users": auth.users,
                "by_email": auth.by_email,
                "tokens": {
                    tok: {
                        **rec,
                        "expires_at": (
                            rec["expires_at"].isoformat()
                            if hasattr(rec.get("expires_at"), "isoformat")
                            else rec.get("expires_at")
                        ),
                    }
                    for tok, rec in auth.tokens.items()
                },
            },
            "carts": carts,
            "previews": {
                k: {
                    **v,
                    "expires_at": (
                        v["expires_at"].isoformat()
                        if hasattr(v.get("expires_at"), "isoformat")
                        else v.get("expires_at")
                    ),
                }
                for k, v in previews.items()
            },
            "orders": orders,
        }
        tmp = f"{STATE_FILE}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, STATE_FILE)


def load_snapshot() -> None:
    if not STATE_FILE or not os.path.exists(STATE_FILE):
        return
    with state_lock:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)

        auth_payload = payload.get("auth") or {}
        loaded_users: dict[str, dict[str, Any]] = {}
        for uid, u in (auth_payload.get("users") or {}).items():
            user_copy = dict(u)
            user_copy["allergens"] = normalize_allergens(user_copy.get("allergens"))
            loaded_users[uid] = user_copy
        auth.users.update(loaded_users)

        for email, uid in (auth_payload.get("by_email") or {}).items():
            if uid in auth.users:
                auth.by_email[email] = uid

        now = datetime.now(timezone.utc)
        for tok, rec in (auth_payload.get("tokens") or {}).items():
            parsed = _to_utc_datetime(rec.get("expires_at"))
            if parsed is not None and now <= parsed and rec.get("user_id") in auth.users:
                auth.tokens[tok] = {**rec, "expires_at": parsed}

        carts.update(payload.get("carts") or {})
        for k, v in (payload.get("previews") or {}).items():
            parsed = _to_utc_datetime(v.get("expires_at"))
            if parsed is not None:
                v = {**v, "expires_at": parsed}
            previews[k] = v
        orders.update(payload.get("orders") or {})


def cart_hash(session_id: str) -> str:
    cart = carts.get(session_id, [])
    return hashlib.sha256(json.dumps(cart, sort_keys=True).encode()).hexdigest()


def cart_total(session_id: str) -> float:
    return round(sum(float(i["price"]) * int(i["qty"]) for i in carts.get(session_id, [])), 2)


def eta_minutes(restaurant: dict[str, Any], restaurant_id: str) -> int:
    menu = store.menus.get(restaurant_id, [])
    avg_prep = int(sum(int(d.get("prep_minutes") or 20) for d in menu) / max(len(menu), 1))
    dist_km = float(restaurant.get("distance_km") or 3.5)
    return avg_prep + math.ceil((max(0.5, dist_km) / 18.0) * 60.0)


def refresh_order(order: dict[str, Any]) -> dict[str, Any]:
    if order.get("cancelled"):
        order["status"] = "CANCELLED"
        return order
    elapsed = float(order.get("sim_elapsed_seconds") or 0)
    idx = max(i for i, off in enumerate(STAGE_OFFSETS_SEC) if elapsed >= off)
    order["status"] = ORDER_STAGES[idx]
    return order


def add_to_cart_internal(req: CartAddRequest, user: dict[str, Any] | None) -> dict[str, Any]:
    target_session = req.session_id or (user["id"] if user else None)
    if not target_session:
        raise HTTPException(status_code=400, detail="session_id is required")
    if user and target_session != user["id"]:
        raise HTTPException(status_code=403, detail="session_id does not match authenticated user")

    with state_lock:
        dish = store.dishes.get(req.dish_id)
        if not dish:
            raise HTTPException(status_code=404, detail="Dish not found")

        restaurant_id = dish.get("restaurant_id")
        rest = store.restaurants.get(restaurant_id) if restaurant_id else None
        if not rest:
            raise HTTPException(status_code=404, detail="Restaurant not found")
        if not rest.get("is_open"):
            raise HTTPException(status_code=409, detail="Restaurant is closed")

        diet_norm = (
            req.diet.strip().lower()
            if isinstance(req.diet, str) and req.diet.strip()
            else (user["diet"] if user else None)
        )
        blocked_norm = set(normalize_allergens(req.blocked_allergens))
        if user:
            blocked_norm.update(normalize_allergens(user.get("allergens")))

        dish_allergens = set(normalize_allergens(dish.get("allergens")))
        matched_allergens = sorted(blocked_norm & dish_allergens)
        if matched_allergens:
            raise HTTPException(
                status_code=422,
                detail={
                    "allowed": False,
                    "status_code": 422,
                    "error": "Constraint violation",
                    "reason": "allergen_violation",
                    "reasons": [f"blocked_allergen:{a}" for a in matched_allergens],
                },
            )

        ok, reasons = dish_matches_constraints(
            dish, diet=diet_norm, blocked_allergens=sorted(blocked_norm)
        )
        if not ok:
            raise HTTPException(
                status_code=422,
                detail={
                    "allowed": False,
                    "status_code": 422,
                    "error": "Constraint violation",
                    "reason": "diet_violation",
                    "reasons": reasons,
                },
            )

        cart = carts.setdefault(target_session, [])
        for existing in cart:
            if existing["dish_id"] == dish["id"]:
                existing["qty"] = int(existing["qty"]) + int(req.qty)
                break
        else:
            cart.append(
                {
                    "dish_id": dish["id"],
                    "name": dish["name"],
                    "price": dish["price"],
                    "qty": req.qty,
                }
            )
        save_snapshot()
        return {"session_id": target_session, "items": list(cart)}


def create_preview_internal(session_id: str, owner_id: str | None, budget: float | None) -> dict[str, Any]:
    with state_lock:
        cart = carts.get(session_id, [])
        if not cart:
            raise HTTPException(status_code=400, detail="Cart is empty")
        total = cart_total(session_id)
        confirmation_id = f"cnf_{secrets.token_urlsafe(12)}"
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=PREVIEW_TTL_SECONDS)
        requires_high_value_ack = total >= HIGH_VALUE_THRESHOLD

        previews[confirmation_id] = {
            "confirmation_id": confirmation_id,
            "session_id": session_id,
            "owner_id": owner_id,
            "items": list(cart),
            "total": total,
            "cart_hash": cart_hash(session_id),
            "expires_at": expires_at,
            "used": False,
        }
        save_snapshot()
        return {
            "confirmation_id": confirmation_id,
            "expires_at": expires_at.isoformat(),
            "session_id": session_id,
            "items": list(cart),
            "total": total,
            "budget": budget,
            "budget_exceeded": budget is not None and total > budget,
            "requires_high_value_ack": requires_high_value_ack,
        }


def place_order_internal(req: OrderRequest, owner_id: str | None) -> dict[str, Any]:
    with state_lock:
        preview = previews.get(req.confirmation_id or "")
        if preview is not None and preview.get("used"):
            raise HTTPException(status_code=409, detail="confirmation_id_already_used")

        cart = carts.get(req.session_id, [])
        if not cart:
            raise HTTPException(status_code=400, detail="Cart is empty")

        gate = checkout_gate(
            cart,
            confirmed=req.confirmed,
            budget=req.budget,
            confirmation_id=req.confirmation_id,
            preview=preview,
            session_id=req.session_id,
            owner_id=owner_id,
            cart_hash=cart_hash(req.session_id),
            high_value_ack=req.high_value_ack,
        )
        if not gate["allowed"]:
            raise HTTPException(status_code=gate.get("status_code", 409), detail=gate)
        if preview is None:
            raise HTTPException(status_code=409, detail="confirmation_id_required")

        preview["used"] = True
        carts[req.session_id] = []
        order_id = f"ord_{secrets.token_hex(6)}"
        order = {
            "order_id": order_id,
            "session_id": req.session_id,
            "owner_id": owner_id,
            "items": list(preview["items"]),
            "total": gate["total"],
            "status": "PLACED",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sim_elapsed_seconds": 0.0,
            "cancelled": False,
        }
        orders[order_id] = order
        save_snapshot()
        return {"status": "confirmed", **order}