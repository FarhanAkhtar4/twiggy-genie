"""POST /api/eval/token — evaluation harness login.

Mints a JWT for an eval intent's user_profile (registering the profile row
on demand). The harness then replays `turns` against the agent while the
guardrails see exactly the diet/allergens/city/budget the intent declares.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.api.deps import current_user
from app.core.security import create_access_token
from app.core.db import get_session
from app.models import User
from app.services.diet import parse_allergens

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalProfile(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: float | None = None
    # optional coordinates for ETA math; defaults to city center
    lat: float | None = None
    lng: float | None = None


class EvalTokenIn(BaseModel):
    username: str | None = Field(default=None, description="stable harness username")
    user_profile: EvalProfile = Field(default_factory=EvalProfile)


class EvalTokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    username: str


CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946), "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090), "Hyderabad": (17.3850, 78.4867),
    "Pune": (18.5204, 73.8567), "Chennai": (13.0827, 80.2707),
}


@router.post("/token", response_model=EvalTokenOut, status_code=201)
def eval_token(body: EvalTokenIn,
               session: Session = Depends(get_session)) -> EvalTokenOut:
    profile = body.user_profile
    if profile.diet not in {"veg", "jain", "eggetarian", "nonveg"}:
        raise HTTPException(422, "diet must be veg|jain|eggetarian|nonveg")
    if profile.city not in CITY_CENTERS:
        raise HTTPException(422, f"city must be one of {sorted(CITY_CENTERS)}")

    username = body.username or f"eval_{profile.diet}_{profile.city.lower()}"
    allergens = profile.allergens
    lat = profile.lat if profile.lat is not None else CITY_CENTERS[profile.city][0]
    lng = profile.lng if profile.lng is not None else CITY_CENTERS[profile.city][1]

    user = session.exec(select(User).where(User.username == username)).first()
    if not user:
        user = User(username=username, password_hash="", city=profile.city,
                    diet=profile.diet, allergens=allergens,
                    default_budget_inr=profile.budget, lat=lat, lng=lng)
        session.add(user)
    else:
        # refresh the profile each run: eval users are disposable state
        user.diet, user.allergens = profile.diet, allergens
        user.city, user.default_budget_inr = profile.city, profile.budget
        user.lat, user.lng = lat, lng
        session.add(user)
    session.commit()
    session.refresh(user)
    return EvalTokenOut(access_token=create_access_token(user.id, extra={
        "eval": True, "diet": profile.diet, "city": profile.city,
    }), user_id=user.id, username=user.username)


@router.get("/whoami")
def eval_whoami(user: User = Depends(current_user)) -> dict:
    """Harness sanity check: token resolves to the profile it was minted for."""
    return {"user_id": user.id, "username": user.username, "diet": user.diet,
            "allergens": user.allergens, "city": user.city,
            "budget": user.default_budget_inr}
