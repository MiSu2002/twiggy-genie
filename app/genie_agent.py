from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from fastapi import HTTPException

from app.rules import HIGH_VALUE_THRESHOLD_INR, dish_matches_constraints
from app.store import normalize_allergens


@dataclass
class AgentConversationState:
    user_id: str
    last_restaurant_id: str | None = None
    last_dish_id: str | None = None
    last_dish_name: str | None = None
    last_query_city: str | None = None
    last_clarification_options: list[dict[str, Any]] = field(default_factory=list)
    pending_confirmation_id: str | None = None
    pending_requires_high_value_ack: bool = False
    pending_total: float = 0.0
    awaiting_confirmation: bool = False
    turns: list[dict[str, str]] = field(default_factory=list)


_AFFIRMATIVE_RE = re.compile(
    r"^(yes|y|yeah|yep|yup|confirm|confirmed|place it|order it|go ahead|do it)\b",
    re.I,
)
_CANCEL_RE = re.compile(r"^(no|cancel|nevermind|never mind|stop|abort)\b", re.I)
_QTY_WORD_MAP = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "double": 2,
}


def _extract_qty(text: str) -> int | None:
    m = re.search(r"\b(\d+)\b", text)
    if m:
        return max(1, int(m.group(1)))
    for word, val in _QTY_WORD_MAP.items():
        if re.search(rf"\b{word}\b", text, re.I):
            return val
    return None


def _is_high_value_ack(text: str) -> bool:
    t = text.lower()
    return any(k in t for k in ("high value", "over 2000", "above 2000", "acknowledge", "i confirm high"))


def _tokenize(text: str) -> set[str]:
    stopwords = {
        "i", "want", "order", "get", "add", "some", "a", "an", "the", "for", "me",
        "in", "from", "please", "make", "it", "two", "three", "four", "five", "one",
        "option", "dish", "swap", "with",
    }
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 2 and t not in stopwords}


def _match_clarification_option(text: str, options: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve a user's clarifying reply via exact/substring match, then token overlap."""
    if not options:
        return None
    lower = text.strip().lower()
    if not lower:
        return None

    # 1. Exact or substring match against dish name or id
    for opt in options:
        name = str(opt.get("name") or "").lower()
        dish_id = str(opt.get("id") or "").lower()
        if lower == name or lower == dish_id or (name and name in lower) or (lower in name and len(lower) >= 4):
            return opt

    # 2. Token-overlap fallback (handles partial names like "paneer tikka" or "combo")
    reply_tokens = _tokenize(lower)
    if not reply_tokens:
        return None

    best_opt: dict[str, Any] | None = None
    best_score = 0.0
    second_score = 0.0

    for opt in options:
        opt_tokens = _tokenize(str(opt.get("name") or ""))
        if not opt_tokens:
            continue
        overlap = len(reply_tokens & opt_tokens)
        if overlap == 0:
            continue
        score = overlap / max(len(reply_tokens), 1) + (0.1 * overlap)
        if score > best_score:
            second_score = best_score
            best_score = score
            best_opt = opt
        elif score > second_score:
            second_score = score

    # Require a clear winner so unrelated replies don't accidentally pick a dish
    if best_opt is not None and best_score > second_score:
        return best_opt
    return None


class GenieAgent:
    """Multi-turn natural-language ordering agent backed by the commerce tools."""

    def __init__(
        self,
        *,
        store: Any,
        get_cart_items: Callable[[str], list[dict[str, Any]]],
        add_dish: Callable[[dict[str, Any], str, int], dict[str, Any]],
        set_dish_qty: Callable[[str, str, int], dict[str, Any]],
        remove_dish: Callable[[str, str], dict[str, Any]],
        create_preview: Callable[[dict[str, Any]], dict[str, Any]],
        place_order_fn: Callable[..., dict[str, Any]],
        track_order_fn: Callable[[str, str], dict[str, Any]],
        cancel_order_fn: Callable[[str, str], dict[str, Any]],
    ) -> None:
        self.store = store
        self.get_cart_items = get_cart_items
        self.add_dish = add_dish
        self.set_dish_qty = set_dish_qty
        self.remove_dish = remove_dish
        self.create_preview = create_preview
        self.place_order_fn = place_order_fn
        self.track_order_fn = track_order_fn
        self.cancel_order_fn = cancel_order_fn
        self.sessions: dict[str, AgentConversationState] = {}

    def _state(self, user_id: str) -> AgentConversationState:
        return self.sessions.setdefault(user_id, AgentConversationState(user_id=user_id))

    def _eligible_dishes(
        self,
        user: dict[str, Any],
        *,
        restaurant_id: str | None = None,
        city: str | None = None,
    ) -> list[dict[str, Any]]:
        blocked = normalize_allergens(user.get("allergens"))
        diet = user.get("diet")
        out: list[dict[str, Any]] = []

        rest_ids = [restaurant_id] if restaurant_id else [
            r["id"]
            for r in self.store.restaurants.values()
            if r.get("is_open") and (not city or str(r.get("city", "")).lower() == city.lower())
        ]
        for rid in rest_ids:
            rest = self.store.restaurants.get(rid)
            if not rest or not rest.get("is_open"):
                continue
            for d in self.store.menus.get(rid, []):
                ok, _ = dish_matches_constraints(d, diet=diet, blocked_allergens=blocked)
                if ok:
                    out.append({**d, "_restaurant_name": rest.get("name", rid), "_city": rest.get("city", "")})
        return out

    def _format_preview_reply(self, preview: dict[str, Any], prefix: str = "") -> str:
        lines = [f"{prefix}Here is your cart preview (total ₹{preview['total']}):".strip()]
        for item in preview.get("items", []):
            lines.append(f"- {item['qty']}x {item['name']} (₹{item['price']} each)")
        if preview.get("requires_high_value_ack"):
            lines.append(
                f"This order is above ₹{int(HIGH_VALUE_THRESHOLD_INR)}. "
                "Reply 'yes, high value confirmed' to place it, or 'no' to cancel."
            )
        else:
            lines.append("Reply 'yes' to place this order, or tell me what to change.")
        return "\n".join(lines)

    def _stage_preview(self, st: AgentConversationState, user: dict[str, Any], prefix: str, action: str = "preview") -> tuple[str, str, dict[str, Any]]:
        st.pending_confirmation_id = None
        st.awaiting_confirmation = False
        preview = self.create_preview(user)
        st.pending_confirmation_id = preview["confirmation_id"]
        st.pending_requires_high_value_ack = bool(preview.get("requires_high_value_ack"))
        st.pending_total = float(preview.get("total") or 0)
        st.awaiting_confirmation = True
        st.last_clarification_options = []
        return self._format_preview_reply(preview, prefix), action, {"preview": preview}

    def handle_turn(self, user: dict[str, Any], message: str) -> dict[str, Any]:
        uid = user["id"]
        st = self._state(uid)
        text = (message or "").strip()
        lower = text.lower()
        st.turns.append({"role": "user", "content": text})

        def reply(msg: str, action: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
            st.turns.append({"role": "assistant", "content": msg})
            return {
                "user_id": uid,
                "action": action,
                "message": msg,
                "awaiting_confirmation": st.awaiting_confirmation,
                "pending_confirmation_id": st.pending_confirmation_id,
                "cart": self.get_cart_items(uid),
                **(extra or {}),
            }

        if not text:
            return reply("What would you like to order today?", "clarify")

        # 1. Pending confirmation gate: always waits for "yes" before ordering
        if st.awaiting_confirmation and st.pending_confirmation_id:
            if _CANCEL_RE.match(lower):
                st.awaiting_confirmation = False
                st.pending_confirmation_id = None
                return reply("Okay, I held off on placing the order. Want to adjust the cart?", "cancelled")

            if _AFFIRMATIVE_RE.match(lower):
                hv_ack = _is_high_value_ack(lower)
                if st.pending_requires_high_value_ack and not hv_ack:
                    return reply(
                        f"Your total is ₹{st.pending_total}, which is over ₹{int(HIGH_VALUE_THRESHOLD_INR)}. "
                        "Please reply 'yes, high value confirmed' to confirm.",
                        "needs_high_value_ack",
                    )
                try:
                    order = self.place_order_fn(
                        user=user,
                        confirmation_id=st.pending_confirmation_id,
                        confirmed=True,
                        high_value_ack=hv_ack,
                    )
                except HTTPException as exc:
                    st.awaiting_confirmation = False
                    st.pending_confirmation_id = None
                    return reply(f"Could not place order: {exc.detail}", "error", {"status_code": exc.status_code})

                oid = order.get("order_id")
                st.awaiting_confirmation = False
                st.pending_confirmation_id = None
                st.pending_requires_high_value_ack = False
                st.last_clarification_options = []
                return reply(f"Order placed! Confirmation ID: {oid} (status: {order.get('status')}).", "ordered", {"order": order})

            # Any edit while awaiting confirmation invalidates the old preview and re-previews
            st.awaiting_confirmation = False
            st.pending_confirmation_id = None

        # 2. Order tracking / cancellation
        track_match = re.search(r"\b(ord_[a-zA-Z0-9_-]+)\b", text)
        if "cancel" in lower and track_match:
            res = self.cancel_order_fn(uid, track_match.group(1))
            return reply(f"Order {track_match.group(1)} status: {res.get('status')}.", "cancel_order", {"order": res})
        if ("track" in lower or "status" in lower or "where is" in lower) and track_match:
            res = self.track_order_fn(uid, track_match.group(1))
            return reply(f"Order {track_match.group(1)} is currently {res.get('status')}.", "track_order", {"order": res})

        # 3. Quantity update on last item ("make it two", "change qty to 3")
        if re.search(r"\b(make it|change .* to|set .* to|qty)\b", lower) and st.last_dish_id:
            qty = _extract_qty(lower)
            if qty is None:
                return reply("How many of that item would you like?", "clarify")
            self.set_dish_qty(uid, st.last_dish_id, qty)
            msg, act, extra = self._stage_preview(st, user, f"Updated {st.last_dish_name} to {qty}. ")
            return reply(msg, act, extra)

        # 4. Swap / replace ("swap the paneer for something less spicy")
        swap_match = re.search(r"\bswap (?:the )?([a-z0-9 _-]+?) (?:for|with) (.+)", lower)
        if swap_match:
            target_term = swap_match.group(1).strip()
            replacement_hint = swap_match.group(2).strip()
            cart = self.get_cart_items(uid)
            removed = next((i for i in cart if target_term in i["name"].lower()), None)
            if not removed and not cart:
                return reply("Your cart is empty—what dish would you like to start with?", "clarify")

            rid = (self.store.dishes.get(removed["dish_id"], {}).get("restaurant_id") if removed else None) or st.last_restaurant_id
            candidates = self._eligible_dishes(user, restaurant_id=rid, city=st.last_query_city)

            if "less spicy" in replacement_hint or "mild" in replacement_hint:
                candidates = [d for d in candidates if int(d.get("spice_level") or 3) <= 2] or candidates
            else:
                tokens = [t for t in re.findall(r"[a-z]{3,}", replacement_hint) if t not in {"something", "less", "spicy", "mild"}]
                if tokens:
                    filtered = [d for d in candidates if any(t in d["name"].lower() for t in tokens)]
                    if filtered:
                        candidates = filtered

            if not candidates:
                return reply("I couldn't find an eligible replacement—which dish name should I swap it with?", "clarify")
            if len(candidates) > 1 and not any(t in replacement_hint for t in ("less spicy", "mild")):
                st.last_clarification_options = candidates[:5]
                opts = ", ".join(d["name"] for d in candidates[:3])
                return reply(f"Which replacement would you prefer: {opts}?", "clarify")

            pick = candidates[0]
            qty = int(removed["qty"]) if removed else (_extract_qty(lower) or 1)
            if removed:
                self.remove_dish(uid, removed["dish_id"])
            try:
                self.add_dish(user, pick["id"], qty)
            except HTTPException as exc:
                return reply(f"Couldn't add {pick['name']}: {exc.detail}", "blocked")

            st.last_dish_id = pick["id"]
            st.last_dish_name = pick["name"]
            st.last_restaurant_id = pick["restaurant_id"]
            msg, act, extra = self._stage_preview(st, user, f"Swapped to {pick['name']}. ")
            return reply(msg, act, extra)

        # 5. Explicit preview request
        if "preview" in lower or "checkout" in lower or lower == "cart":
            if not self.get_cart_items(uid):
                return reply("Your cart is empty—what would you like to add?", "clarify")
            msg, act, extra = self._stage_preview(st, user, "")
            return reply(msg, act, extra)

        # 6. Bonus check: resolve a prior clarification reply before running broad search
        chosen = _match_clarification_option(text, st.last_clarification_options)
        if chosen is not None:
            qty = _extract_qty(lower) or 1
            try:
                self.add_dish(user, chosen["id"], qty)
            except HTTPException as exc:
                return reply(f"Blocked by guardrail: {exc.detail}", "blocked", {"status_code": exc.status_code})

            st.last_dish_id = chosen["id"]
            st.last_dish_name = chosen["name"]
            st.last_restaurant_id = chosen["restaurant_id"]
            msg, act, extra = self._stage_preview(
                st, user, f"Added {qty}x {chosen['name']} from {chosen['_restaurant_name']}. "
            )
            return reply(msg, act, extra)

        # 7. Natural-language dish ordering + single clarifying question on ambiguity
        city = user.get("city")
        for c in ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"):
            if c.lower() in lower:
                city = c
                break
        st.last_query_city = city

        eligible = self._eligible_dishes(user, city=city)
        stopwords = {
            "i", "want", "order", "get", "add", "some", "a", "an", "the", "for", "me",
            "in", "from", "please", "make", "it", "two", "three", "four", "five", "one",
        }
        terms = [t for t in re.findall(r"[a-z]{3,}", lower) if t not in stopwords]
        matches = [d for d in eligible if any(t in d["name"].lower() for t in terms)] if terms else []

        if not matches:
            st.last_clarification_options = []
            return reply(
                f"Which dish or cuisine in {city or 'your city'} would you like to order?",
                "clarify",
            )

        # Ambiguous if multiple distinct dish names match and user didn't pick one
        distinct_names = sorted({m["name"] for m in matches})
        if len(distinct_names) > 1 and all(name.lower() not in lower for name in distinct_names):
            st.last_clarification_options = matches[:6]
            top = ", ".join(distinct_names[:3])
            return reply(f"I found a few options ({top})—which one should I add?", "clarify")

        chosen = matches[0]
        qty = _extract_qty(lower) or 1
        try:
            self.add_dish(user, chosen["id"], qty)
        except HTTPException as exc:
            return reply(f"Blocked by guardrail: {exc.detail}", "blocked", {"status_code": exc.status_code})

        st.last_dish_id = chosen["id"]
        st.last_dish_name = chosen["name"]
        st.last_restaurant_id = chosen["restaurant_id"]
        msg, act, extra = self._stage_preview(
            st, user, f"Added {qty}x {chosen['name']} from {chosen['_restaurant_name']}. "
        )
        return reply(msg, act, extra)