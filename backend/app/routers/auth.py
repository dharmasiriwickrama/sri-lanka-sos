"""Authentication, API key management (hashed), and API usage analytics endpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db_sqlite import get_db
from app.models import ApiKey, ApiUsageLog, AuditLog, Subscription, User
from app.security import (
    create_access_token,
    decode_access_token,
    generate_api_key,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["Authentication & Commercial API Keys"])


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=160)
    organization: str = Field(default="", max_length=160)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: str = Field(default="read:all", max_length=255)


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
    user = db.query(User).filter_by(id=int(payload["sub"]), is_active=True).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")
    return user


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(req: RegisterRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    existing = db.query(User).filter_by(email=req.email.lower()).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    user = User(
        email=req.email.lower(),
        password_hash=hash_password(req.password),
        full_name=req.full_name,
        organization=req.organization,
        role="user",
    )
    db.add(user)
    db.flush()

    sub = Subscription(user_id=user.id, tier="free", rate_limit_per_min=120, daily_quota=5000, status="active")
    db.add(sub)
    db.add(AuditLog(actor_id=user.id, action="user.register", resource_type="user", resource_id=str(user.id)))
    db.commit()

    token = create_access_token(user.id, user.email, user.role)
    return {
        "user": {"id": user.id, "email": user.email, "full_name": user.full_name, "organization": user.organization, "tier": "free"},
        "access_token": token,
        "token_type": "bearer",
    }


@router.post("/login")
def login(req: LoginRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    user = db.query(User).filter_by(email=req.email.lower(), is_active=True).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    token = create_access_token(user.id, user.email, user.role)
    return {
        "user": {"id": user.id, "email": user.email, "full_name": user.full_name, "role": user.role},
        "access_token": token,
        "token_type": "bearer",
    }


@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
def create_api_key(
    req: CreateApiKeyRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    plaintext, prefix, key_hash = generate_api_key()
    key_row = ApiKey(
        user_id=user.id,
        key_prefix=prefix,
        key_hash=key_hash,
        name=req.name,
        scopes=req.scopes,
        is_active=True,
    )
    db.add(key_row)
    db.flush()
    db.add(AuditLog(actor_id=user.id, action="api_key.create", resource_type="api_key", resource_id=str(key_row.id)))
    db.commit()
    return {
        "id": key_row.id,
        "name": key_row.name,
        "key_prefix": prefix,
        "api_key": plaintext,
        "warning": "Store this API key securely now. It is stored hashed (SHA-256) and will not be shown again.",
    }


@router.get("/api-keys")
def list_api_keys(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    keys = db.query(ApiKey).filter_by(user_id=user.id).order_by(ApiKey.created_at.desc()).all()
    return {
        "items": [
            {
                "id": k.id,
                "name": k.name,
                "key_prefix": k.key_prefix,
                "scopes": k.scopes,
                "is_active": k.is_active,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                "created_at": k.created_at.isoformat(),
            }
            for k in keys
        ]
    }


@router.get("/usage")
def api_usage_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    total_calls = db.query(func.count(ApiUsageLog.id)).scalar() or 0
    avg_latency = db.query(func.avg(ApiUsageLog.latency_ms)).scalar() or 0.0
    top_endpoints = (
        db.query(ApiUsageLog.endpoint, func.count(ApiUsageLog.id).label("calls"))
        .group_by(ApiUsageLog.endpoint)
        .order_by(func.count(ApiUsageLog.id).desc())
        .limit(10)
        .all()
    )
    return {
        "total_requests": int(total_calls),
        "avg_latency_ms": round(float(avg_latency), 2),
        "top_endpoints": [{"endpoint": e, "calls": int(c)} for e, c in top_endpoints],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
