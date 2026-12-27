import hashlib
import hmac
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field

from app.store import normalize_allergens

TOKEN_TTL_HOURS = int(os.getenv("AUTH_TOKEN_TTL_HOURS", "24"))
VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}
AUTH_BYPASS_ENABLED = os.getenv("TWIGGY_AUTH_BYPASS", "").strip().lower() in {"1", "true", "yes"}
BYPASS_EMAIL = os.getenv("TWIGGY_BYPASS_EMAIL", "admin@twiggy.com").strip().lower()
BYPASS_PASSWORD = os.getenv("TWIGGY_BYPASS_PASSWORD", "admintest")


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


def _hash_password(password: str, salt: str) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
    except ValueError:
        return False
    actual = _hash_password(password, salt).split("$", 1)[1]
    return hmac.compare_digest(actual, expected)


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


def normalize_profile(
    diet: str | None,
    allergens: list[str] | None,
    city: str | None,
    budget: float | None,
) -> dict[str, Any]:
    diet_norm = (diet or "nonveg").strip().lower()
    if diet_norm not in VALID_DIETS:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid diet '{diet}'. Expected one of {sorted(VALID_DIETS)}.",
        )
    return {
        "diet": diet_norm,
        "allergens": normalize_allergens(allergens),
        "city": (city or "Bengaluru").strip(),
        "budget": float(budget if budget is not None else 500.0),
    }


def extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise HTTPException(status_code=401, detail="Expected Bearer token")
    return value.strip()


class AuthStore:
    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.users_by_id: dict[str, dict[str, Any]] = {}
        self.user_id_by_email: dict[str, str] = {}
        self.tokens: dict[str, dict[str, Any]] = {}
        self._on_change = on_change
        self._lock = threading.RLock()

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        with self._lock:
            self._on_change = callback

    def _persist(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _issue_token(self, user_id: str) -> str:
        token = f"tg_{secrets.token_urlsafe(24)}"
        self.tokens[token] = {
            "user_id": user_id,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS),
        }
        return token

    def signup(self, req: SignupRequest) -> dict[str, Any]:
        with self._lock:
            email_key = req.email.strip().lower()
            if email_key in self.user_id_by_email:
                raise HTTPException(status_code=409, detail="Email already registered")
            profile = normalize_profile(req.diet, req.allergens, req.city, req.budget)
            user_id = f"usr_{secrets.token_hex(8)}"
            user = {
                "id": user_id,
                "email": email_key,
                "name": req.name.strip() or email_key.split("@")[0],
                "address": req.address.strip() or f"{profile['city']} Central",
                "password_hash": _hash_password(req.password, secrets.token_hex(8)),
                **profile,
            }
            self.users_by_id[user_id] = user
            self.user_id_by_email[email_key] = user_id
            token = self._issue_token(user_id)
            self._persist()
            return {"user_id": user_id, "token": token, "profile": self.public_user(user)}

    def login(self, req: LoginRequest) -> dict[str, Any]:
        with self._lock:
            email_key = req.email.strip().lower()
            user_id = self.user_id_by_email.get(email_key)
            user = self.users_by_id.get(user_id or "")
            if not user or not _verify_password(req.password, user["password_hash"]):
                if (
                    AUTH_BYPASS_ENABLED
                    and hmac.compare_digest(email_key, BYPASS_EMAIL)
                    and hmac.compare_digest(req.password, BYPASS_PASSWORD)
                ):
                    return self.issue_bypass_session(email_key)
                raise HTTPException(status_code=401, detail="Invalid credentials")
            token = self._issue_token(user_id)
            self._persist()
            return {"user_id": user_id, "token": token, "profile": self.public_user(user)}

    def issue_bypass_session(self, email: str) -> dict[str, Any]:
        with self._lock:
            email_key = email.strip().lower()
            user_id = self.user_id_by_email.get(email_key)
            if not user_id:
                profile = normalize_profile("veg", [], "Bengaluru", 500.0)
                user_id = f"usr_{secrets.token_hex(8)}"
                self.users_by_id[user_id] = {
                    "id": user_id,
                    "email": email_key,
                    "name": "Twiggy Admin",
                    "address": "Bengaluru Central",
                    "password_hash": "",
                    "is_bypass": True,
                    **profile,
                }
                self.user_id_by_email[email_key] = user_id
            token = self._issue_token(user_id)
            self._persist()
            return {
                "user_id": user_id,
                "token": token,
                "profile": self.public_user(self.users_by_id[user_id]),
                "bypass": True,
            }

    def update_profile(self, user_id: str, req: ProfileUpdateRequest) -> dict[str, Any]:
        with self._lock:
            user = self.users_by_id.get(user_id)
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            profile = normalize_profile(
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
            elif req.city is not None and req.address is None:
                user["address"] = f"{profile['city']} Central"
            self._persist()
            return {"user_id": user_id, "profile": self.public_user(user)}

    def create_eval_user(self, req: EvalTokenRequest) -> dict[str, str]:
        with self._lock:
            profile = normalize_profile(req.diet, req.allergens, req.city, req.budget)
            user_id = f"eval_{secrets.token_hex(8)}"
            while user_id in self.users_by_id:
                user_id = f"eval_{secrets.token_hex(8)}"
            user = {
                "id": user_id,
                "email": f"{user_id}@eval.twiggy.local",
                "name": "Eval User",
                "address": req.address.strip() or f"{profile['city']} Eval Hub",
                "password_hash": "",
                "is_eval": True,
                **profile,
            }
            self.users_by_id[user_id] = user
            token = self._issue_token(user_id)
            self._persist()
            return {"token": token, "user_id": user_id, "session_id": user_id}

    def resolve_token(self, token: str) -> dict[str, Any]:
        with self._lock:
            rec = self.tokens.get(token)
            if not rec:
                raise HTTPException(status_code=401, detail="Invalid or missing bearer token")
            expires_at = _to_utc_datetime(rec.get("expires_at"))
            if expires_at is None or datetime.now(timezone.utc) > expires_at:
                self.tokens.pop(token, None)
                self._persist()
                raise HTTPException(status_code=401, detail="Bearer token expired")
            user = self.users_by_id.get(rec["user_id"])
            if not user:
                raise HTTPException(status_code=401, detail="User not found")
            normalized_user = dict(user)
            normalized_user["allergens"] = normalize_allergens(user.get("allergens"))
            return normalized_user

    def resolve_authorization(self, authorization: str | None) -> dict[str, Any]:
        return self.resolve_token(extract_bearer_token(authorization))

    def export_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "users_by_id": self.users_by_id,
                "user_id_by_email": self.user_id_by_email,
                "tokens": {
                    tok: {
                        **rec,
                        "expires_at": (
                            rec["expires_at"].isoformat()
                            if hasattr(rec.get("expires_at"), "isoformat")
                            else rec.get("expires_at")
                        ),
                    }
                    for tok, rec in self.tokens.items()
                },
            }

    def load_snapshot(self, payload: dict[str, Any] | None) -> None:
        if not payload:
            return
        with self._lock:
            users = payload.get("users_by_id") or {}
            emails = payload.get("user_id_by_email") or {}
            self.users_by_id.update(users)
            self.user_id_by_email.update(emails)
            now = datetime.now(timezone.utc)
            for tok, rec in (payload.get("tokens") or {}).items():
                parsed = _to_utc_datetime(rec.get("expires_at"))
                if parsed is not None and now <= parsed and rec.get("user_id") in self.users_by_id:
                    self.tokens[tok] = {**rec, "expires_at": parsed}

    @staticmethod
    def public_user(user: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in user.items() if k != "password_hash"}
        out["allergens"] = normalize_allergens(user.get("allergens"))
        return out


auth_store = AuthStore()


def get_current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    return auth_store.resolve_authorization(authorization)