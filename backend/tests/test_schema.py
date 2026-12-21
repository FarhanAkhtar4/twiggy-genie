"""Schema integrity tests (Commit 3).

These verify the *database-level* guarantees we promised:
- CHECK/UNIQUE constraints actually reject bad data (guardrails fail-closed
  even if application code has a bug).
- Fail-closed nullability: unknown allergens / jain_friendly / contains_egg
  are representable as NULL.
- One active cart per user; one order per confirmation (idempotency core);
  one restaurant per cart is application-enforced but FK-checked.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.models import (
    Cart,
    CartItem,
    MenuItem,
    Order,
    OrderConfirmation,
    Restaurant,
    User,
)
import app.models as m


def _user(session: Session, username="alice", **kw) -> User:
    u = User(username=username, password_hash="x", city="Mumbai", **kw)
    session.add(u)
    session.flush()
    return u


def _restaurant(session: Session, slug="r1", **kw) -> Restaurant:
    r = Restaurant(name="R", slug=slug, city="Mumbai", cuisine="North Indian", **kw)
    session.add(r)
    session.flush()
    return r


def _menu_item(session: Session, restaurant_id: str, **kw) -> MenuItem:
    item = MenuItem(
        restaurant_id=restaurant_id, name="Paneer Tikka", price_inr=250.0,
        is_veg=True, prep_time_mins=15, **kw,
    )
    session.add(item)
    session.flush()
    return item


# ── constraint enforcement ───────────────────────────────────────────────────

@pytest.mark.parametrize("bad_status", ["PLACED ", "COOKED", "SHIPPED", "placed"])
def test_order_status_check_rejects_unknown_status(session, bad_status):
    u = _user(session)
    o = Order(
        user_id=u.id, confirmation_id="does-not-exist", status=bad_status,
        subtotal_inr=100, total_inr=100, items_snapshot={},
    )
    session.add(o)
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_menu_price_and_prep_checks(session):
    r = _restaurant(session)
    with pytest.raises(IntegrityError):
        session.add(MenuItem(
            restaurant_id=r.id, name="X", price_inr=-1, is_veg=True, prep_time_mins=10,
        ))
        session.flush()
    session.rollback()
    with pytest.raises(IntegrityError):
        session.add(MenuItem(
            restaurant_id=r.id, name="X", price_inr=100, is_veg=True, prep_time_mins=0,
        ))
        session.flush()
    session.rollback()


def test_spice_level_check_rejects_out_of_range(session):
    r = _restaurant(session)
    with pytest.raises(IntegrityError):
        session.add(MenuItem(
            restaurant_id=r.id, name="X", price_inr=100, is_veg=True,
            prep_time_mins=10, spice_level=7,
        ))
        session.flush()
    session.rollback()


# ── fail-closed nullability (M5 core) ──────────────────────────────────────

def test_unknown_allergens_jain_and_egg_storable_as_null(session):
    r = _restaurant(session)
    item = MenuItem(
        restaurant_id=r.id, name="Mystery Dish", price_inr=99, is_veg=True,
        prep_time_mins=10, allergens=None, jain_friendly=None, contains_egg=None,
    )
    session.add(item)
    session.flush()  # no error => unknown data representable for fail-closed filters
    assert item.allergens is None and item.jain_friendly is None and item.contains_egg is None


# ── cart semantics ───────────────────────────────────────────────────────────

def test_one_cart_per_user_unique(session):
    u = _user(session)
    session.add(Cart(user_id=u.id))
    session.flush()
    session.add(Cart(user_id=u.id))
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_cart_restaurant_nullable_until_first_item(session):
    u = _user(session)
    c = Cart(user_id=u.id, restaurant_id=None, version=0)
    session.add(c)
    session.flush()
    assert c.restaurant_id is None and c.version == 0


def test_cart_item_unique_per_menu_item(session):
    u = _user(session)
    r = _restaurant(session)
    item = _menu_item(session, r.id)
    c = Cart(user_id=u.id, restaurant_id=r.id)
    session.add(c)
    session.flush()
    session.add(CartItem(cart_id=c.id, menu_item_id=item.id, qty=1))
    session.flush()
    session.add(CartItem(cart_id=c.id, menu_item_id=item.id, qty=2))
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


# ── confirmation / order (idempotency core) ─────────────────────────────────

def test_confirmation_defaults_and_ttl_fields(session):
    u = _user(session)
    c = Cart(user_id=u.id)
    session.add(c)
    session.flush()
    conf = OrderConfirmation(
        user_id=u.id, cart_id=c.id, snapshot={}, total_inr=199.0,
        high_value=False, cart_version=c.version,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    session.add(conf)
    session.flush()
    assert conf.consumed_at is None  # single-use starts unconsumed


def test_one_order_per_confirmation_unique(session):
    u = _user(session)
    c = Cart(user_id=u.id)
    session.add(c)
    session.flush()
    conf = OrderConfirmation(
        user_id=u.id, cart_id=c.id, snapshot={}, total_inr=100.0,
        cart_version=0, expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    session.add(conf)
    session.flush()
    o1 = Order(
        user_id=u.id, confirmation_id=conf.id, subtotal_inr=100, total_inr=100,
        items_snapshot={},
    )
    session.add(o1)
    session.flush()
    o2 = Order(
        user_id=u.id, confirmation_id=conf.id, subtotal_inr=100, total_inr=100,
        items_snapshot={},
    )
    session.add(o2)
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_order_user_fk_rejects_unknown_user(session):
    o = Order(
        user_id="no-such-user", confirmation_id="whatever", subtotal_inr=1,
        total_inr=1, items_snapshot={},
    )
    session.add(o)
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_deleting_restaurant_cascades_menu_items(session):
    r = _restaurant(session, slug="doomed")
    _menu_item(session, r.id)
    session.delete(r)
    session.flush()
    assert session.exec(select(MenuItem).where(MenuItem.restaurant_id == r.id)).all() == []
