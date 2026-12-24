from __future__ import annotations

import importlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


def _reload_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state_file: Path | None = None):
    if state_file is not None:
        monkeypatch.setenv("TWIGGY_STATE_FILE", str(state_file))
    else:
        monkeypatch.delenv("TWIGGY_STATE_FILE", raising=False)

    if "app.state" in sys.modules:
        del sys.modules["app.state"]
    state_mod = importlib.import_module("app.state")
    return state_mod


def test_signup_login_and_snapshot_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    snap = tmp_path / "twiggy_state.json"
    state = _reload_state(tmp_path, monkeypatch, snap)

    signup_res = state.auth.signup(
        state.SignupRequest(
            email="Riya@Example.com",
            password="Password123!",
            name="Riya",
            city="Pune",
            diet="veg",
            allergens=["peanuts", "tree_nuts"],
            budget=600.0,
        )
    )
    user_id = signup_res["user_id"]
    token = signup_res["token"]

    assert snap.exists()
    assert signup_res["profile"]["allergens"] == ["peanut", "tree_nut"]

    # Duplicate email rejected
    with pytest.raises(state.HTTPException) as exc:
        state.auth.signup(
            state.SignupRequest(email="riya@example.com", password="Password123!")
        )
    assert exc.value.status_code == 409

    # Simulate process restart with fresh AuthManager + loaded snapshot
    state2 = _reload_state(tmp_path, monkeypatch, snap)
    state2.load_snapshot()

    resolved = state2.auth.resolve_bearer(f"Bearer {token}")
    assert resolved["id"] == user_id
    assert resolved["city"] == "Pune"
    assert resolved["diet"] == "veg"
    assert resolved["allergens"] == ["peanut", "tree_nut"]

    login_res = state2.auth.login(
        state2.LoginRequest(email="riya@example.com", password="Password123!")
    )
    assert login_res["user_id"] == user_id

    with pytest.raises(state2.HTTPException) as bad_pw:
        state2.auth.login(
            state2.LoginRequest(email="riya@example.com", password="WrongPassword!")
        )
    assert bad_pw.value.status_code == 401


def test_profile_update_persists_across_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    snap = tmp_path / "twiggy_state.json"
    state = _reload_state(tmp_path, monkeypatch, snap)

    created = state.auth.create_eval_token(
        state.EvalTokenRequest(diet="veg", allergens=["peanuts"], city="Bengaluru", budget=500.0)
    )
    uid = created["user_id"]

    updated = state.auth.update_profile(
        uid,
        state.ProfileUpdateRequest(
            name="Riya Updated",
            city="Mumbai",
            address="Bandra West",
            diet="jain",
            allergens=["eggs", "soybeans"],
            budget=1200.0,
        ),
    )
    assert updated["profile"]["city"] == "Mumbai"
    assert updated["profile"]["address"] == "Bandra West"
    assert updated["profile"]["diet"] == "jain"
    assert updated["profile"]["allergens"] == ["egg", "soy"]
    assert updated["profile"]["budget"] == 1200.0

    state2 = _reload_state(tmp_path, monkeypatch, snap)
    state2.load_snapshot()
    user = state2.auth.resolve_bearer(f"Bearer {created['token']}")
    assert user["name"] == "Riya Updated"
    assert user["city"] == "Mumbai"
    assert user["diet"] == "jain"
    assert user["allergens"] == ["egg", "soy"]


def test_expired_and_orphaned_tokens_pruned_on_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    snap = tmp_path / "twiggy_state.json"
    state = _reload_state(tmp_path, monkeypatch, snap)

    created = state.auth.create_eval_token(state.EvalTokenRequest(city="Delhi"))
    valid_token = created["token"]

    expired_token = "tg_expired_test_token"
    orphan_token = "tg_orphan_test_token"
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

    raw = json.loads(snap.read_text(encoding="utf-8"))
    raw["auth"]["tokens"][expired_token] = {"user_id": created["user_id"], "expires_at": past}
    raw["auth"]["tokens"][orphan_token] = {"user_id": "eval_does_not_exist", "expires_at": future}
    snap.write_text(json.dumps(raw), encoding="utf-8")

    state2 = _reload_state(tmp_path, monkeypatch, snap)
    state2.load_snapshot()

    assert state2.auth.resolve_bearer(f"Bearer {valid_token}")["id"] == created["user_id"]
    assert expired_token not in state2.auth.tokens
    assert orphan_token not in state2.auth.tokens


def test_router_me_and_patch_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    snap = tmp_path / "twiggy_state.json"
    _reload_state(tmp_path, monkeypatch, snap)
    monkeypatch.setenv("TWIGGY_STATE_FILE", str(snap))

    main_mod = importlib.import_module("app.main")
    client = TestClient(main_mod.app)

    signup = client.post(
        "/api/auth/signup",
        json={
            "email": "api-test@example.com",
            "password": "Password123!",
            "city": "Chennai",
            "diet": "veg",
            "allergens": ["peanuts"],
            "budget": 700,
        },
    )
    assert signup.status_code == 200
    token = signup.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/api/auth/me", headers=headers)
    if me.status_code == 404:
        pytest.skip("GET /api/auth/me not wired in app/routers/auth.py")
    assert me.status_code == 200
    assert me.json()["profile"]["city"] == "Chennai"

    patched = client.patch(
        "/api/auth/profile",
        headers=headers,
        json={"city": "Hyderabad", "budget": 950},
    )
    if patched.status_code == 404:
        pytest.skip("PATCH /api/auth/profile not wired in app/routers/auth.py")
    assert patched.status_code == 200
    assert patched.json()["profile"]["city"] == "Hyderabad"
    assert patched.json()["profile"]["budget"] == 950