import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException

from app.state import (
    EvalTokenRequest,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    auth,
    get_current_user,
    save_snapshot,
    state_lock,
)

router = APIRouter(prefix="/api", tags=["auth"])

AUTH_BYPASS_ENABLED = os.getenv("TWIGGY_AUTH_BYPASS", "").strip().lower() in {"1", "true", "yes"}
BYPASS_EMAIL = os.getenv("TWIGGY_BYPASS_EMAIL", "admin@twiggy.com").strip().lower()
BYPASS_PASSWORD = os.getenv("TWIGGY_BYPASS_PASSWORD", "admintest")


def _issue_bypass_session(email: str) -> dict:
    email_key = email.strip().lower()
    with state_lock:
        uid = auth.by_email.get(email_key)
        if not uid:
            profile = auth._normalize_profile("veg", [], "Bengaluru", 500.0)
            uid = f"usr_{secrets.token_hex(8)}"
            auth.users[uid] = {
                "id": uid,
                "email": email_key,
                "name": "Twiggy Admin",
                "address": "Bengaluru Central",
                "pw": "",
                "is_bypass": True,
                **profile,
            }
            auth.by_email[email_key] = uid

        token = f"tg_{secrets.token_urlsafe(24)}"
        auth.tokens[token] = {
            "user_id": uid,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=24),
        }
        save_snapshot()

        return {
            "user_id": uid,
            "token": token,
            "profile": auth._public(auth.users[uid]),
            "bypass": True,
        }


@router.post("/auth/signup")
def signup(req: SignupRequest):
    return auth.signup(req)


@router.post("/auth/login")
def login(req: LoginRequest):
    email = req.email.strip().lower()
    try:
        return auth.login(req)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise

    if (
        AUTH_BYPASS_ENABLED
        and hmac.compare_digest(email, BYPASS_EMAIL)
        and hmac.compare_digest(req.password, BYPASS_PASSWORD)
    ):
        return _issue_bypass_session(email)

    raise HTTPException(status_code=401, detail="Invalid credentials")


@router.get("/auth/me")
def get_me(user: dict = Depends(get_current_user)):
    return {"user_id": user["id"], "profile": auth._public(user)}


@router.patch("/auth/profile")
@router.put("/auth/profile")
def update_profile(req: ProfileUpdateRequest, user: dict = Depends(get_current_user)):
    return auth.update_profile(user["id"], req)


@router.post("/eval/token")
def eval_token(req: EvalTokenRequest):
    return auth.create_eval_token(req)