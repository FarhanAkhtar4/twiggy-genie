"""HTTP auth dependency: Bearer token → User row (401 otherwise)."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from jose import JWTError
from sqlmodel import Session, select

from app.core.security import decode_token
from app.core.db import get_session
from app.models import User


def bearer_token(request: Request) -> str:
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if not auth or not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    return auth.split(None, 1)[1].strip()


def current_user(request: Request, session: Session = Depends(get_session)) -> User:
    token = bearer_token(request)
    try:
        payload = decode_token(token)
    except JWTError as e:
        raise HTTPException(status_code=401, detail="invalid or expired token") from e
    user = session.exec(select(User).where(User.id == payload.get("sub"))).first()
    if not user:
        raise HTTPException(status_code=401, detail="unknown user")
    return user
