"""Menu search + filtering service (shared by API and MCP tools).

Applies: closed-restaurant guard, diet/allergen compliance (fail-closed),
strict price ceilings ("under ₹300" = <, not <=), spice bounds, and ETA
ceiling (prep + travel via user coordinates). Returns plain dicts so both
the REST API and the MCP server serialize identically.
"""

from __future__ import annotations

from sqlmodel import Session, select

from app.models import MenuItem, Restaurant
from app.services import diet as diet_svc
from app.services import eta as eta_svc


def find_restaurants(
    session: Session,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    user_lat: float | None = None,
    user_lng: float | None = None,
    max_eta_mins: int | None = None,
    only_open: bool = True,
    limit: int = 20,
) -> list[dict]:
    stmt = select(Restaurant)
    if only_open:
        stmt = stmt.where(Restaurant.is_open == True)  # noqa: E712
    if city:
        stmt = stmt.where(Restaurant.city == city)
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine == cuisine)
    rows = session.exec(stmt).all()

    out: list[dict] = []
    for r in rows:
        item: dict = {
            "dataset_id": r.dataset_id,
            "name": r.name,
            "city": r.city,
            "cuisine": r.cuisine,
            "rating": r.rating,
            "is_open": r.is_open,
            "description": r.description,  # UNTRUSTED text; callers render as data
        }
        if user_lat is not None and user_lng is not None and r.lat and r.lng:
            distance_km = eta_svc.haversine_km(user_lat, user_lng, r.lat, r.lng)
            item["distance_km"] = round(distance_km, 2)
        out.append(item)
    return out[:limit]


def find_dishes(
    session: Session,
    *,
    diet: str,
    allergens: list[str],
    city: str | None = None,
    cuisine: str | None = None,
    max_price_inr: float | None = None,
    min_price_inr: float | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    max_eta_mins: int | None = None,
    user_lat: float | None = None,
    user_lng: float | None = None,
    limit: int = 25,
) -> list[dict]:
    """Dish search with all guardrails applied. `max_price_inr` is strict (<)."""
    stmt = select(MenuItem, Restaurant).join(Restaurant, MenuItem.restaurant_id == Restaurant.id)
    if city:
        stmt = stmt.where(Restaurant.city == city)
    if cuisine:
        stmt = stmt.where(MenuItem.cuisine == cuisine)
    rows = session.exec(stmt).all()

    out: list[dict] = []
    for dish, rest in rows:
        if not rest.is_open:  # closed-restaurant guard
            continue
        if not dish.is_available:
            continue
        if max_price_inr is not None and dish.price_inr >= max_price_inr:
            continue  # strict: "under ₹300" means < 300
        if min_price_inr is not None and dish.price_inr < min_price_inr:
            continue
        if not diet_svc.dish_allowed_for_user(
            dish, diet=diet, allergens=allergens
        ):
            continue
        if not diet_svc.spice_ok(dish.spice_level, min_spice=min_spice, max_spice=max_spice):
            continue
        item: dict = {
            "dataset_id": dish.dataset_id,
            "restaurant_dataset_id": rest.dataset_id,
            "restaurant_name": rest.name,
            "name": dish.name,
            "description": dish.description,  # UNTRUSTED text
            "price_inr": dish.price_inr,
            "is_veg": dish.is_veg,
            "contains_egg": dish.contains_egg,
            "jain_friendly": dish.jain_friendly,
            "spice_level": dish.spice_level,
            "allergens": dish.allergens,
            "prep_time_mins": dish.prep_time_mins,
            "cuisine": dish.cuisine,
            "city": rest.city,
        }
        if user_lat is not None and user_lng is not None and rest.lat and rest.lng:
            item["eta_mins"] = eta_svc.eta_mins(
                dish.prep_time_mins, rest.lat, rest.lng, user_lat, user_lng
            )
            if max_eta_mins is not None and item["eta_mins"] > max_eta_mins:
                continue
            item["distance_km"] = round(
                eta_svc.haversine_km(user_lat, user_lng, rest.lat, rest.lng), 2
            )
        out.append(item)
    return out[:limit]


def get_menu(session: Session, restaurant_dataset_id: str,
             *, diet: str, allergens: list[str]) -> list[dict]:
    """Full menu of one restaurant with diet/allergen compliance flags.

    Returns every available dish with `compliant: bool` so the agent can show
    a menu honestly (non-compliant dishes visible but flagged) while guards
    still reject adding them (MCP add_to_cart re-checks).
    """
    rest = session.exec(
        select(Restaurant).where(Restaurant.dataset_id == restaurant_dataset_id)
    ).first()
    if not rest:
        raise ValueError(f"restaurant {restaurant_dataset_id!r} not found")
    rows = session.exec(
        select(MenuItem)
        .where(MenuItem.restaurant_id == rest.id)
        .where(MenuItem.is_available == True)  # noqa: E712
    ).all()
    out: list[dict] = []
    for dish in rows:
        out.append({
            "dataset_id": dish.dataset_id,
            "name": dish.name,
            "price_inr": dish.price_inr,
            "is_veg": dish.is_veg,
            "contains_egg": dish.contains_egg,
            "jain_friendly": dish.jain_friendly,
            "spice_level": dish.spice_level,
            "allergens": dish.allergens,
            "prep_time_mins": dish.prep_time_mins,
            "compliant": diet_svc.dish_allowed_for_user(
                dish, diet=diet, allergens=allergens
            ),
        })
    return [{"restaurant": {"dataset_id": rest.dataset_id, "name": rest.name,
                            "city": rest.city, "is_open": rest.is_open,
                            "rating": rest.rating},
             "dishes": out}]
