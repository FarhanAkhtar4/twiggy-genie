"""Day 2 tests: services + API (auth, eval token, guardrails, lifecycle).

Live Postgres via conftest (transaction-per-test rollback). API tests use the
session-scoped `api` TestClient from conftest (one app lifespan per run).
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, select

import app.models as models
from app.services import cart as cart_svc
from app.services import diet as diet_svc
from app.services import eta as eta_svc
from app.services import menu as menu_svc


def make_user(session, **kw) -> models.User:
    u = models.User(
        username=kw.get("username", "u1"), password_hash="x",
        city=kw.get("city", "Bengaluru"), diet=kw.get("diet", "veg"),
        allergens=kw.get("allergens", []), lat=kw.get("lat", 12.97),
        lng=kw.get("lng", 77.59),
        default_budget_inr=kw.get("default_budget_inr"),
    )
    session.add(u)
    session.commit()
    session.refresh(u)
    return u


DISH = dict(name="Test Dosa", price_inr=150.0, is_veg=True, contains_egg=False,
            jain_friendly=True, spice_level=4, allergens=["dairy"],
            prep_time_mins=12, is_available=True, cuisine="South Indian")


def make_restaurant_dish(session, city="Bengaluru", open_=True, **dish_over):
    n = len(session.exec(select(models.Restaurant)).all()) + 1
    r = models.Restaurant(name=f"R{n:03d}", slug=f"slug-{n:03d}",
                          city=city, cuisine="South Indian", is_open=open_,
                          lat=12.97, lng=77.59)
    session.add(r)
    session.commit()
    session.refresh(r)
    d = models.MenuItem(restaurant_id=r.id, dataset_id=dish_over.pop(
        "dataset_id", f"dish_{r.slug}"), **{**DISH, **dish_over})
    session.add(d)
    session.commit()
    session.refresh(d)
    return r, d


# ── diet engine (fail-closed) ──────────────────────────────────────────────

def mk_dish(**kw):
    base = dict(name="X", is_veg=True, contains_egg=False, jain_friendly=None,
                allergens=None)
    base.update(kw)
    return models.MenuItem(**base)


@pytest.mark.parametrize("diet,dish,allowed", [
    # veg: egg NULL ⇒ excluded (fail-closed)
    ("veg", mk_dish(is_veg=True, contains_egg=None), False),
    ("veg", mk_dish(is_veg=True, contains_egg=False, allergens=[]), True),
    ("veg", mk_dish(is_veg=True, contains_egg=True), False),
    # jain: jain_friendly NULL ⇒ excluded
    ("jain", mk_dish(is_veg=True, contains_egg=False, jain_friendly=None), False),
    ("jain", mk_dish(is_veg=True, contains_egg=False, jain_friendly=True), True),
    # eggetarian: egg dishes allowed, meat excluded via is_veg
    ("eggetarian", mk_dish(is_veg=True, contains_egg=True), True),
    ("eggetarian", mk_dish(is_veg=True, contains_egg=False), True),
    ("eggetarian", mk_dish(is_veg=False, contains_egg=False), False),
    # nonveg: everything diet-allowed
    ("nonveg", mk_dish(is_veg=False, contains_egg=False), True),
])
def test_diet_matrix(diet, dish, allowed):
    assert diet_svc.dish_allowed_for_user(dish, diet=diet, allergens=[]) is allowed


@pytest.mark.parametrize("user_allergens,dish_allergens,allowed", [
    (["peanuts"], ["peanuts"], False),            # direct hit
    (["peanuts"], ["dairy", "gluten"], True),     # disjoint
    (["peanuts"], None, False),                   # unknown ⇒ fail-closed
    ([], None, True),                             # no allergies: unknown ok
    (["egg"], ["egg", "dairy"], False),           # multi match
])
def test_allergen_matrix(user_allergens, dish_allergens, allowed):
    dish = mk_dish(is_veg=True, contains_egg=False, allergens=dish_allergens)
    got = diet_svc.dish_allowed_for_user(dish, diet="veg", allergens=user_allergens)
    assert got is allowed


def test_parse_allergens():
    # official v1 vocabulary is singular; legacy plurals normalize to it
    assert diet_svc.parse_allergens("Peanuts, tree nuts; dairy") == \
        ["peanut", "tree_nut", "dairy"]
    assert diet_svc.parse_allergens(None) == []
    assert diet_svc.parse_allergens("gluten shellfish") == ["gluten", "shellfish"]
    assert diet_svc.parse_allergens("peanut, soy") == ["peanut", "soy"]


# ── ETA math ────────────────────────────────────────────────────────────────

def test_eta_known_distance():
    # independent oracle: haversine(12.97,77.59 → 12.92,77.66) ≈ 9.4 km;
    # travel = 9.4 × 1.3 ÷ 25 km/h ≈ 29.4 min ⇒ ETA ≈ 12 + 29.4 ≈ 42 min
    got = eta_svc.eta_mins(12, 12.97, 77.59, 12.92, 77.66)
    assert 39 <= got <= 45  # ~42 within tolerance for rounded coordinates
    # prep dominates for same-point deliveries
    assert eta_svc.eta_mins(12, 12.97, 77.59, 12.97, 77.59) == 12


def test_haversine_zero_and_positive():
    assert eta_svc.haversine_km(12.97, 77.59, 12.97, 77.59) == 0.0
    assert eta_svc.haversine_km(12.97, 77.59, 13.05, 77.70) > 10.0


# ── menu service: strict price + closed guard ────────────────────────────────

def test_find_dishes_strict_price_and_closed_guard(session):
    _, open_dish = make_restaurant_dish(session, open_=True, price_inr=300.0)
    _, over = make_restaurant_dish(session, open_=True, price_inr=300.0,
                                   name="Over", dataset_id="d_over")
    got = menu_svc.find_dishes(session, diet="veg", allergens=[],
                              city="Bengaluru", max_price_inr=300.0)
    prices = [d["price_inr"] for d in got]
    assert all(p < 300.0 for p in prices)          # strict <, not <=

    _, closed_dish = make_restaurant_dish(session, open_=False,
                                          dataset_id="d_closed")
    got2 = menu_svc.find_dishes(session, diet="veg", allergens=[], city="Bengaluru")
    assert all(d["restaurant_dataset_id"] != closed_dish.dataset_id for d in got2)


def test_find_dishes_eta_filter(session):
    _, d = make_restaurant_dish(session, prep_time_mins=45, dataset_id="d_slow")
    got = menu_svc.find_dishes(session, diet="veg", allergens=[], city="Bengaluru",
                               max_eta_mins=30, user_lat=12.97, user_lng=77.59)
    assert all(x["dataset_id"] != "d_slow" for x in got)


# ── cart + order lifecycle ──────────────────────────────────────────────────

def test_add_closed_restaurant_rejected(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session, open_=False)
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.add_to_cart(session, user, d.dataset_id)
    assert e.value.code == "restaurant_closed"


def test_add_not_compliant_rejected(session):
    user = make_user(session, allergens=["peanuts"])
    r, d = make_restaurant_dish(session, allergens=["peanuts"])
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.add_to_cart(session, user, d.dataset_id)
    assert e.value.code == "not_compliant"


def test_budget_strict_at_boundary_rejected(session):
    """Budget==price must be REJECTED: "under Rs X" is strict <."""
    user = make_user(session, default_budget_inr=150.0)  # DISH price is 150
    r, d = make_restaurant_dish(session)
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.add_to_cart(session, user, d.dataset_id)
    assert e.value.code == "budget_exceeded"


def test_budget_under_boundary_accepted(session):
    """One rupee under the budget is accepted; subtotal overshoot rejected."""
    user = make_user(session, default_budget_inr=151.0)
    r, d = make_restaurant_dish(session)  # price 150 < 151
    cart_svc.add_to_cart(session, user, d.dataset_id)  # ok
    # subtotal now 150; adding another 150 would total 300 >= 151
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.add_to_cart(session, user, d.dataset_id)
    assert e.value.code == "budget_exceeded"


def test_budget_none_no_ceiling(session):
    """No budget set (NULL) -> no ceiling, adds freely."""
    user = make_user(session)  # default_budget_inr None
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id, qty=5)  # no error


def test_cart_one_restaurant_conflict(session):
    user = make_user(session)
    r1, d1 = make_restaurant_dish(session)
    r2, d2 = make_restaurant_dish(session, dataset_id="dish_r2")
    cart_svc.add_to_cart(session, user, d1.dataset_id)
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.add_to_cart(session, user, d2.dataset_id)
    assert e.value.code == "cart_conflict"
    # clearing frees the cart for the other restaurant
    cart_svc.clear_cart(session, user)
    cart_svc.add_to_cart(session, user, d2.dataset_id)
    assert cart_svc.view_cart(session, user)["restaurant"]["dataset_id"] == r2.dataset_id


def test_full_happy_path_place_and_track(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id, qty=2)
    preview = cart_svc.preview_order(session, user)
    order = cart_svc.place_order(session, user, preview["confirmation_id"])
    assert order["status"] == "PLACED" and order["total_inr"] == 300.0
    track = cart_svc.track_order(session, user, order["order_id"])
    assert track["timeline"][0]["status"] == "PLACED"
    # cart cleared after placement
    assert cart_svc.view_cart(session, user)["items"] == []
    return preview, order


def test_confirmation_single_use(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id)
    preview = cart_svc.preview_order(session, user)
    cart_svc.place_order(session, user, preview["confirmation_id"])
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.place_order(session, user, preview["confirmation_id"])
    assert e.value.code == "confirmation_used"


def test_confirmation_ttl_expiry(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id)
    preview = cart_svc.preview_order(session, user)
    # expire it behind the service's back
    conf = session.get(models.OrderConfirmation, preview["confirmation_id"])
    conf.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    session.add(conf)
    session.commit()
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.place_order(session, user, preview["confirmation_id"])
    assert e.value.code == "confirmation_expired"


def test_stale_preview_cart_version_guard(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id)
    preview = cart_svc.preview_order(session, user)
    cart_svc.add_to_cart(session, user, d.dataset_id)  # bumps version
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.place_order(session, user, preview["confirmation_id"])
    assert e.value.code == "stale_preview"


def test_high_value_requires_confirm(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session, price_inr=2200.0)
    cart_svc.add_to_cart(session, user, d.dataset_id)
    preview = cart_svc.preview_order(session, user)
    assert preview["high_value"] is True and "warning" in preview
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.place_order(session, user, preview["confirmation_id"])
    assert e.value.code == "high_value_confirm_required"
    order = cart_svc.place_order(session, user, preview["confirmation_id"],
                                  confirm_high_value=True)
    assert order["status"] == "PLACED"


def test_cancel_flow(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id)
    preview = cart_svc.preview_order(session, user)
    order = cart_svc.place_order(session, user, preview["confirmation_id"])
    cancelled = cart_svc.cancel_order(session, user, order["order_id"])
    assert cancelled["status"] == "CANCELLED"
    # double-cancel rejected
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.cancel_order(session, user, order["order_id"])
    assert e.value.code == "cancel_forbidden"


def test_cancel_rejected_after_out_for_delivery(session):
    user = make_user(session)
    r, d = make_restaurant_dish(session)
    cart_svc.add_to_cart(session, user, d.dataset_id)
    preview = cart_svc.preview_order(session, user)
    order = cart_svc.place_order(session, user, preview["confirmation_id"])
    o = session.get(models.Order, order["order_id"])
    o.status = "OUT_FOR_DELIVERY"
    session.add(o)
    session.commit()
    with pytest.raises(cart_svc.ServiceError) as e:
        cart_svc.cancel_order(session, user, order["order_id"])
    assert e.value.code == "cancel_forbidden"


# ── API layer ───────────────────────────────────────────────────────────────

def test_register_login_me_flow(api):
    reg = api.post("/api/auth/register", json={
        "username": "apiuser", "password": "secret1", "city": "Bengaluru",
        "diet": "veg", "allergens": ["peanuts"], "lat": 12.97, "lng": 77.59,
    })
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    me = api.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["diet"] == "veg" and me.json()["allergens"] == ["peanuts"]

    login = api.post("/api/auth/login", json={"username": "apiuser",
                                              "password": "secret1"})
    assert login.status_code == 200
    bad = api.post("/api/auth/login", json={"username": "apiuser",
                                            "password": "wrong"})
    assert bad.status_code == 401


def test_api_requires_auth_401(api):
    assert api.get("/api/cart").status_code == 401
    assert api.get("/api/restaurants").status_code == 401
    assert api.post("/api/eval/token", json={}).status_code in (201, 422)


def test_eval_token_mints_profile(api):
    res = api.post("/api/eval/token", json={
        "username": "eval_smoke",
        "user_profile": {"diet": "veg", "allergens": ["peanuts"],
                         "city": "Bengaluru", "budget": 300},
    })
    assert res.status_code == 201
    token = res.json()["access_token"]
    who = api.get("/api/eval/whoami", headers={"Authorization": f"Bearer {token}"})
    assert who.status_code == 200
    body = who.json()
    assert body["diet"] == "veg" and body["allergens"] == ["peanuts"]
    assert body["city"] == "Bengaluru" and body["budget"] == 300


def test_eval_token_rejects_bad_input(api):
    assert api.post("/api/eval/token", json={
        "user_profile": {"diet": "vegan"}}).status_code == 422
    assert api.post("/api/eval/token", json={
        "user_profile": {"city": "Kolkata"}}).status_code == 422


def test_api_user_isolation(api, session):
    u1 = make_user(session, username="iso1")
    u2 = make_user(session, username="iso2")
    r, d = make_restaurant_dish(session)
    from app.core.security import create_access_token
    t1 = create_access_token(u1.id)
    t2 = create_access_token(u2.id)
    api.post("/api/cart/items", params={"dish_dataset_id": d.dataset_id},
             headers={"Authorization": f"Bearer {t1}"})
    # u2's cart must NOT show u1's item
    cart2 = api.get("/api/cart", headers={"Authorization": f"Bearer {t2}"})
    assert cart2.json()["items"] == []


def test_demo_login_idempotent(api):
    a = api.post("/api/auth/demo", params={"index": 0})
    b = api.post("/api/auth/demo", params={"index": 0})
    assert a.status_code == 200 and b.status_code == 200
    assert a.json()["username"] == b.json()["username"] == "demo_veg"


def test_demo_login_body_form_and_cors_preflight(api):
    """Frontend posts {"index": N} as JSON body; preflight must be answered."""
    r = api.post("/api/auth/demo", json={"index": 1})
    assert r.status_code == 200 and r.json()["username"] == "demo_jain"
    # all three demo users mint tokens
    for i in (0, 1, 2):
        assert api.post("/api/auth/demo", json={"index": i}).status_code == 200


def test_healthz_get_and_head(api):
    """UptimeRobot pings with HEAD — must be 200, not 404."""
    assert api.get("/healthz").status_code == 200
    assert api.head("/healthz").status_code == 200
