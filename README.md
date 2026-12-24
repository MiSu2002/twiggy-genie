# Twiggy Genie

High-reliability food ordering agent built with **React**, **FastAPI**, **httpx**, and **Gemini (`google-genai`)**. Safety-critical rules—diet enforcement, blocked allergens, open-restaurant gating, explicit confirmation, and `> ₹2,000` re-confirmation—are enforced deterministically on the server rather than left to prompt compliance.

## Highlights

- **Deterministic guardrails in code:** Hard server-side checks for allergens, diet (`veg`, `jain`, `eggetarian`, `nonveg`), open-venue status, two-step order confirmation, and high-value (`> ₹2,000`) re-confirmation.
- **Soft-budget & bulk-order handling:** Treats `profile.budget` as a preference/warning during cart staging while surfacing over-budget and high-value totals before checkout.
- **Resilient agent loop:** Manual tool calling with automatic function calling disabled, per-turn `get_menu` caps, compact payloads, and `429`/`503` retry backoff with jitter.
- **Checkpointed evaluation harness:** Resume-capable evaluation (`eval/agent_eval.py`) with ground-truth constraint verification against `seed/dishes.json`.

### app/store.py
Loads the JSON files once at startup, keeps id as the primary key, initializes cart/catalog structures, avoids mutating raw files, and provides allergen normalization (normalize_allergen, normalize_allergens, e.g., peanuts → peanut).

### app/auth.py
Password hashing, bearer token issuance/lookup, POST /api/eval/token, get_current_user / get_optional_user dependencies, and normalized profile handling.

### app/rules.py 
Deterministic diet/allergen checks, open-restaurant gating, distance-based ETA, order_previews (TTL + single-use + user/cart hash binding), and PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED simulator.

### app/genie_agent.py
Multi-turn natural-language ordering agent (GenieAgent) supporting "make it two", swaps (e.g., "swap the paneer for something less spicy"), single-question disambiguation with stateful option tracking (last_clarification_options + token-overlap fallback), preview-before-order gating with confirmation_id rotation, high-value ack, and order tracking/cancellation.

### app/state.py
Shared singletons and persistence helpers (store, auth, carts, previews, orders, state_lock, save_snapshot, load_snapshot, add_to_cart_internal, create_preview_internal, place_order_internal, PREVIEW_TTL_SECONDS via TWIGGY_PREVIEW_TTL_SECONDS) to prevent circular imports across routers and MCP.

### app/routers/__init__.py
Exports the modular FastAPI routers (auth, catalog, cart, orders, genie).

### app/routers/auth.py
Authentication and evaluation token routes (/api/auth/signup, /api/auth/login, /api/eval/token).

### app/routers/catalog.py
Restaurant discovery and menu eligibility endpoints (/restaurants, /restaurants/{restaurant_id}/menu).

### app/routers/cart.py
Cart mutation and inspection routes (/cart/add, /cart/items, /cart/{session_id}) backed by add_to_cart_internal and shared guardrails.

### app/routers/orders.py
Preview, checkout, tracking, cancellation, and simulation-tick routes (/orders/preview, /orders, /orders/{order_id}, /orders/{order_id}/cancel, /orders/{order_id}/sim-tick).

### app/routers/genie.py
Thin router wiring GenieAgent to shared app/state.py helpers and exposing /api/genie/turn and /api/genie/reset.

### app/mcp_server.py
Streamable HTTP MCP server exposing the 8 required tools, reading the caller’s Authorization: Bearer token per request, normalizing user allergen context, and scoping every cart/preview/order call to that user.

### app/main.py
FastAPI app mounting /mcp with shared lifespan management (snapshot load/save, order simulator loop, MCP session manager), Bearer gate middleware, and router registration (auth, catalog, cart, orders, genie).

### tests/verify_m4_genie.py
Integration test suite for the M4 Genie agent covering ambiguous disambiguation, preview-before-order gating, "make it two", swaps, confirmation_id rotation, "no" cancellation, "yes" order placement, and tracking/cancellation.

### tests/verify_m5_guardrails.py
Negative guardrail verification suite covering allergen blocks, diet blocks, high-value (> ₹2,000) re-confirmation, preview TTL expiry (TWIGGY_PREVIEW_TTL_WAIT_SECONDS), and prompt-injection isolation.

### eval/agent_eval.py
Checkpointed, resume-capable evaluation harness verifying agent behavior and constraints against ground truth.

### seed/dishes.json
Seed catalog/dish dataset used for ground-truth constraint verification.

## Quick Start

### 1. Backend (FastAPI)

```bash
uvicorn app.main:app --reload --port 8000