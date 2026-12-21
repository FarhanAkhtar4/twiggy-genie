"""Thin REST routers over the shared services (agent uses MCP; humans/scripts use these)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from app.api.deps import current_user
from app.core.db import get_session
from app.models import User
from app.services import cart as cart_svc
from app.services import menu as menu_svc

router = APIRouter(prefix="/api", tags=["commerce"])


@router.get("/restaurants")
def restaurants(
    city: str | None = None, cuisine: str | None = None,
    limit: int = Query(default=20, le=50),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> list[dict]:
    return menu_svc.find_restaurants(
        session, city=city, cuisine=cuisine, user_lat=user.lat, user_lng=user.lng,
        limit=limit,
    )


@router.get("/dishes")
def dishes(
    cuisine: str | None = None, max_price_inr: float | None = None,
    min_spice: int | None = None, max_spice: int | None = None,
    max_eta_mins: int | None = None, limit: int = Query(default=25, le=50),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> list[dict]:
    return menu_svc.find_dishes(
        session, diet=user.diet, allergens=user.allergens, city=user.city,
        cuisine=cuisine, max_price_inr=max_price_inr,
        min_spice=min_spice, max_spice=max_spice,
        max_eta_mins=max_eta_mins, user_lat=user.lat, user_lng=user.lng, limit=limit,
    )


@router.get("/menu/{restaurant_dataset_id}")
def menu(restaurant_dataset_id: str,
         user: User = Depends(current_user),
         session: Session = Depends(get_session)) -> list[dict]:
    try:
        return menu_svc.get_menu(session, restaurant_dataset_id,
                                diet=user.diet, allergens=user.allergens)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/cart")
def get_cart(user: User = Depends(current_user),
             session: Session = Depends(get_session)) -> dict:
    return cart_svc.view_cart(session, user)


@router.post("/cart/items")
def add_item(dish_dataset_id: str, qty: int = 1,
             user: User = Depends(current_user),
             session: Session = Depends(get_session)) -> dict:
    try:
        return cart_svc.add_to_cart(session, user, dish_dataset_id, qty)
    except cart_svc.ServiceError as e:
        raise HTTPException(422, {"code": e.code, "detail": e.message})


@router.delete("/cart/items/{dish_dataset_id}")
def remove_item(dish_dataset_id: str, qty: int = 1,
                user: User = Depends(current_user),
                session: Session = Depends(get_session)) -> dict:
    try:
        return cart_svc.remove_from_cart(session, user, dish_dataset_id, qty)
    except cart_svc.ServiceError as e:
        raise HTTPException(422, {"code": e.code, "detail": e.message})


@router.delete("/cart")
def clear(user: User = Depends(current_user),
          session: Session = Depends(get_session)) -> dict:
    return cart_svc.clear_cart(session, user)


@router.post("/cart/preview")
def preview(user: User = Depends(current_user),
            session: Session = Depends(get_session)) -> dict:
    try:
        return cart_svc.preview_order(session, user)
    except cart_svc.ServiceError as e:
        raise HTTPException(422, {"code": e.code, "detail": e.message})
