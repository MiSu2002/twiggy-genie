from fastapi import APIRouter, Depends

from app.state import (
    EvalTokenRequest,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    auth,
    get_current_user,
)

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/signup")
def signup(req: SignupRequest):
    return auth.signup(req)


@router.post("/auth/login")
def login(req: LoginRequest):
    return auth.login(req)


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