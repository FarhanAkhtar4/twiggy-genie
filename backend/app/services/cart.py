"""Cart + order lifecycle service — the transactional core both APIs share.

Guards implemented here (single source of truth; API and MCP are thin skins):
- closed-restaurant guard on add
- diet/allergen re-check on EVERY add (menu visibility is not authorization)
- one-restaurant-per-cart rule (B4): adding from a second restaurant asks the
  user to clear first — raises CartConflict
- cart_version optimistic check inside place_order (user tweak #1): a stale
  preview can never be replayed after the cart changed
- confirmation TTL (5 min) + single-use (consumed_at) + confirm_high_value
  for totals > ₹2,000 (B2/B3)
- cancel only from PLACED/ACCEPTED/PREPARING (B6)
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select

from app.models import (
    CANCEL_ALLOWED_STATUSES,
    CONFIRMATION_TTL_MIN,
    HIGH_VALUE_THRESHOLD_INR,
    Cart,
    CartItem,
    MenuItem,
    Order,
    OrderConfirmation,
    OrderEvent,
    Restaurant,
    User,
)
from app.services import diet as diet_svc
from app.services import eta as eta_svc

DELIVERY_FEE_INR = 0.0  # flat fee (B5)


class ServiceError(Exception):
    """Deterministic, user-facing error; message is safe to show the user."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _get_or_create_cart(session: Session, user: User) -> Cart:
    cart = session.exec(select(Cart).where(Cart.user_id == user.id)).first()
    if not cart:
        cart = Cart(user_id=user.id)
        session.add(cart)
        session.commit()
        session.refresh(cart)
    return cart


def add_to_cart(session: Session, user: User, dish_dataset_id: str,
                qty: int = 1) -> dict:
    if qty < 1 or qty > 99:
        raise ServiceError("invalid_qty", "quantity must be between 1 and 99")
    dish = session.exec(
        select(MenuItem).where(MenuItem.dataset_id == dish_dataset_id)
    ).first()
    if not dish:
        raise ServiceError("dish_not_found", f"dish {dish_dataset_id!r} not found")
    if not dish.is_available:
        raise ServiceError("dish_unavailable", f"{dish.name} is currently unavailable")

    rest = session.get(Restaurant, dish.restaurant_id)
    if not rest.is_open:
        raise ServiceError(
            "restaurant_closed",
            f"{rest.name} is currently closed; please pick an open restaurant",
        )

    # guardrails re-run at write time — menu visibility ≠ authorization
    if not diet_svc.dish_allowed_for_user(
        dish, diet=user.diet, allergens=user.allergens
    ):
        raise ServiceError(
            "not_compliant",
            f"{dish.name} does not satisfy your dietary profile "
            f"({user.diet}, allergens: {', '.join(user.allergens) or 'none'})",
        )

    cart = _get_or_create_cart(session, user)
    if cart.restaurant_id and cart.restaurant_id != rest.id:
        current = session.get(Restaurant, cart.restaurant_id)
        raise ServiceError(
            "cart_conflict",
            f"your cart already has items from {current.name}; "
            "clear it first if you want to order from this restaurant",
        )
    cart.restaurant_id = rest.id

    # strict budget ceiling ("under Rs X" = strict <): both the new line
    # and the resulting cart subtotal must stay strictly below the budget
    budget = user.default_budget_inr
    if budget is not None:
        line_total = dish.price_inr * qty
        existing_subtotal = 0.0
        for ci in session.exec(
            select(CartItem).where(CartItem.cart_id == cart.id)
        ).all():
            ci_dish = session.get(MenuItem, ci.menu_item_id)
            if ci_dish:
                existing_subtotal += ci_dish.price_inr * ci.qty
        if not (existing_subtotal + line_total) < budget:
            raise ServiceError(
                "budget_exceeded",
                f"adding {dish.name} (Rs {existing_subtotal + line_total:.0f} "
                f"total) would not stay strictly under your Rs {budget:.0f} budget",
            )

    existing = session.exec(
        select(CartItem)
        .where(CartItem.cart_id == cart.id)
        .where(CartItem.menu_item_id == dish.id)
    ).first()
    if existing:
        if existing.qty + qty > 99:
            raise ServiceError("invalid_qty", "total quantity would exceed 99")
        existing.qty += qty
    else:
        session.add(CartItem(cart_id=cart.id, menu_item_id=dish.id, qty=qty))
    cart.version += 1
    session.commit()
    session.refresh(cart)
    return view_cart(session, user)


def view_cart(session: Session, user: User) -> dict:
    cart = session.exec(select(Cart).where(Cart.user_id == user.id)).first()
    if not cart:
        return {"items": [], "total_inr": 0.0, "cart_version": 0,
                "restaurant": None, "restaurant_open": None}
    items: list[dict] = []
    subtotal = 0.0
    for ci in session.exec(
        select(CartItem).where(CartItem.cart_id == cart.id)
    ).all():
        dish = session.get(MenuItem, ci.menu_item_id)
        items.append({
            "dish_dataset_id": dish.dataset_id,
            "name": dish.name,
            "qty": ci.qty,
            "price_inr": dish.price_inr,
            "line_total_inr": round(dish.price_inr * ci.qty, 2),
        })
        subtotal += dish.price_inr * ci.qty
    rest = session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    return {
        "items": items,
        "subtotal_inr": round(subtotal, 2),
        "delivery_fee_inr": DELIVERY_FEE_INR,
        "total_inr": round(subtotal + DELIVERY_FEE_INR, 2),
        "cart_version": cart.version,
        "restaurant": {"dataset_id": rest.dataset_id, "name": rest.name,
                       "city": rest.city} if rest else None,
        "restaurant_open": rest.is_open if rest else None,
    }


def remove_from_cart(session: Session, user: User, dish_dataset_id: str,
                     qty: int = 1) -> dict:
    cart = session.exec(select(Cart).where(Cart.user_id == user.id)).first()
    if not cart:
        raise ServiceError("cart_empty", "your cart is empty")
    dish = session.exec(
        select(MenuItem).where(MenuItem.dataset_id == dish_dataset_id)
    ).first()
    if not dish:
        raise ServiceError("dish_not_found", f"dish {dish_dataset_id!r} not found")
    ci = session.exec(
        select(CartItem)
        .where(CartItem.cart_id == cart.id)
        .where(CartItem.menu_item_id == dish.id)
    ).first()
    if not ci:
        raise ServiceError("item_not_in_cart", f"{dish.name} is not in your cart")
    if qty >= ci.qty:
        session.delete(ci)
        remaining = session.exec(
            select(CartItem).where(CartItem.cart_id == cart.id)
        ).all()
        if not remaining:
            cart.restaurant_id = None  # cart freed for a new restaurant
    else:
        ci.qty -= qty
    cart.version += 1
    session.commit()
    return view_cart(session, user)


def clear_cart(session: Session, user: User) -> dict:
    cart = session.exec(select(Cart).where(Cart.user_id == user.id)).first()
    if cart:
        for ci in session.exec(
            select(CartItem).where(CartItem.cart_id == cart.id)
        ).all():
            session.delete(ci)
        cart.restaurant_id = None
        cart.version += 1
        session.commit()
    return view_cart(session, user)


def preview_order(session: Session, user: User) -> dict:
    """Snapshot the cart + compute ETA; returns confirmation_id (valid 5 min)."""
    cart_view = view_cart(session, user)
    if not cart_view["items"]:
        raise ServiceError("cart_empty", "your cart is empty; nothing to preview")

    cart = session.exec(select(Cart).where(Cart.user_id == user.id)).first()
    rest = session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    if not rest.is_open:
        raise ServiceError(
            "restaurant_closed",
            f"{rest.name} is currently closed; your cart cannot be previewed",
        )

    eta = None
    if user.lat is not None and user.lng is not None and rest.lat and rest.lng:
        slowest_prep = max(
            ci and session.get(MenuItem, ci.menu_item_id).prep_time_mins or 0
            for ci in session.exec(
                select(CartItem).where(CartItem.cart_id == cart.id)
            ).all()
        )
        eta = eta_svc.eta_mins(slowest_prep, rest.lat, rest.lng, user.lat, user.lng)

    total = cart_view["total_inr"]
    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_id=cart.id,
        snapshot=cart_view,
        total_inr=total,
        high_value=total > HIGH_VALUE_THRESHOLD_INR,
        cart_version=cart.version,
        expires_at=datetime.now(UTC) + timedelta(minutes=CONFIRMATION_TTL_MIN),
    )
    session.add(confirmation)
    session.commit()
    session.refresh(confirmation)
    result = {
        "confirmation_id": confirmation.id,
        "expires_at": confirmation.expires_at.isoformat(),
        "cart_version": cart.version,
        "items": cart_view["items"],
        "total_inr": total,
        "delivery_fee_inr": DELIVERY_FEE_INR,
        "eta_mins": eta,
        "high_value": confirmation.high_value,
        "high_value_threshold_inr": HIGH_VALUE_THRESHOLD_INR,
    }
    if confirmation.high_value:
        result["warning"] = (
            f"this order totals ₹{total:,.0f} (above ₹{HIGH_VALUE_THRESHOLD_INR:,.0f}); "
            "pass confirm_high_value=true when placing to confirm"
        )
    return result


def place_order(session: Session, user: User, confirmation_id: str,
                confirm_high_value: bool = False) -> dict:
    conf = session.get(OrderConfirmation, confirmation_id)
    if not conf or conf.user_id != user.id:
        raise ServiceError("invalid_confirmation", "unknown confirmation id")
    if conf.consumed_at is not None:
        raise ServiceError(
            "confirmation_used", "this confirmation was already used; preview again"
        )
    if datetime.now(UTC) > conf.expires_at:
        raise ServiceError(
            "confirmation_expired",
            "confirmation expired (5-minute window); preview again",
        )

    cart = session.get(Cart, conf.cart_id)
    # optimistic guard: preview must match the CURRENT cart state
    if cart is None or cart.version != conf.cart_version:
        raise ServiceError(
            "stale_preview",
            "your cart changed since this preview; preview again",
        )

    if conf.high_value and not confirm_high_value:
        raise ServiceError(
            "high_value_confirm_required",
            f"total ₹{conf.total_inr:,.0f} exceeds ₹{HIGH_VALUE_THRESHOLD_INR:,.0f}; "
            "re-run place_order with confirm_high_value=true",
        )

    snapshot = dict(conf.snapshot)
    conf.consumed_at = datetime.now(UTC)  # single-use, inside the same txn

    order = Order(
        user_id=user.id,
        confirmation_id=conf.id,
        status="PLACED",
        subtotal_inr=snapshot.get("subtotal_inr", conf.total_inr),
        total_inr=conf.total_inr,
        eta_mins=snapshot.get("eta_mins"),
        items_snapshot=snapshot,
    )
    session.add(order)
    session.add(OrderEvent(order_id=order.id, status="PLACED"))
    # clear the cart after a successful placement
    for ci in session.exec(
        select(CartItem).where(CartItem.cart_id == cart.id)
    ).all():
        session.delete(ci)
    cart.restaurant_id = None
    cart.version += 1
    session.commit()
    session.refresh(order)
    return {
        "order_id": order.id,
        "status": order.status,
        "total_inr": order.total_inr,
        "eta_mins": order.eta_mins,
        "placed_at": order.placed_at.isoformat(),
        "items": snapshot.get("items", []),
    }


def track_order(session: Session, user: User, order_id: str) -> dict:
    order = session.get(Order, order_id)
    if not order or order.user_id != user.id:
        raise ServiceError("order_not_found", "no such order for this user")
    events = session.exec(
        select(OrderEvent).where(OrderEvent.order_id == order.id)
    ).all()
    return {
        "order_id": order.id,
        "status": order.status,
        "total_inr": order.total_inr,
        "eta_mins": order.eta_mins,
        "placed_at": order.placed_at.isoformat(),
        "timeline": [
            {"status": e.status, "occurred_at": e.occurred_at.isoformat()} for e in events
        ],
    }


def cancel_order(session: Session, user: User, order_id: str) -> dict:
    order = session.get(Order, order_id)
    if not order or order.user_id != user.id:
        raise ServiceError("order_not_found", "no such order for this user")
    if order.status not in CANCEL_ALLOWED_STATUSES:
        raise ServiceError(
            "cancel_forbidden",
            f"order is {order.status}; cancellation is only possible while "
            "PLACED, ACCEPTED or PREPARING",
        )
    order.status = "CANCELLED"
    session.add(OrderEvent(order_id=order.id, status="CANCELLED"))
    session.commit()
    session.refresh(order)
    return {"order_id": order.id, "status": order.status}
