"""Auth endpoints: register / login (JWT) + demo logins for the walkthrough."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.api.deps import current_user
from app.core.security import create_access_token, hash_password, verify_password
from app.core.db import get_session
from app.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    full_name: str | None = None
    city: str = Field(default="Bengaluru")
    address_line: str | None = None
    lat: float | None = None
    lng: float | None = None
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget_inr: float | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    username: str


@router.post("/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn, session: Session = Depends(get_session)) -> TokenOut:
    if body.diet not in {"veg", "jain", "eggetarian", "nonveg"}:
        raise HTTPException(422, "diet must be veg|jain|eggetarian|nonveg")
    if session.exec(select(User).where(User.username == body.username)).first():
        raise HTTPException(409, "username already taken")
    user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        full_name=body.full_name,
        city=body.city,
        address_line=body.address_line,
        lat=body.lat, lng=body.lng,
        diet=body.diet,
        allergens=body.allergens,
        default_budget_inr=body.default_budget_inr,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return TokenOut(access_token=create_access_token(user.id),
                    user_id=user.id, username=user.username)


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, session: Session = Depends(get_session)) -> TokenOut:
    user = session.exec(select(User).where(User.username == body.username)).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "invalid credentials")
    return TokenOut(access_token=create_access_token(user.id),
                    user_id=user.id, username=user.username)


DEMO_USERS = [
    # (username, password, city, diet, allergens, lat, lng) — walkthrough cast
    ("demo_veg", "demo1234", "Bengaluru", "veg", ["peanuts"], 12.96, 77.60),
    ("demo_jain", "demo1234", "Mumbai", "jain", [], 19.04, 72.86),
    ("demo_nonveg", "demo1234", "Delhi", "nonveg", ["shellfish"], 28.61, 77.21),
]


class DemoIn(BaseModel):
    index: int = 0


@router.post("/demo", response_model=TokenOut)
def demo_login(index: int = 0, body: DemoIn | None = None,
               session: Session = Depends(get_session)) -> TokenOut:
    """Create-on-demand demo accounts (idempotent) with preset profiles.

    Accepts the index as a query param (?index=N) OR a JSON body
    ({"index": N}) — the frontend sends the body form.
    """
    if body is not None and body.index is not None:
        index = body.index
    if not 0 <= index < len(DEMO_USERS):
        raise HTTPException(404, "no such demo user index")
    username, password, city, diet, allergens, lat, lng = DEMO_USERS[index]
    user = session.exec(select(User).where(User.username == username)).first()
    if not user:
        user = User(username=username, password_hash=hash_password(password),
                    city=city, diet=diet, allergens=allergens, lat=lat, lng=lng)
        session.add(user)
        session.commit()
        session.refresh(user)
    return TokenOut(access_token=create_access_token(user.id),
                    user_id=user.id, username=user.username)


@router.get("/me")
def me(user: User = Depends(current_user)) -> dict:
    return {
        "user_id": user.id, "username": user.username, "city": user.city,
        "diet": user.diet, "allergens": user.allergens,
        "lat": user.lat, "lng": user.lng, "default_budget_inr": user.default_budget_inr,
    }
