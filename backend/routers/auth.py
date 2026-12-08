import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from uuid import UUID

import jwt
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import (
    OAuth2PasswordBearer,
    OAuth2PasswordRequestForm,
)
from jwt.exceptions import InvalidTokenError
from pydantic import BaseModel
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import User


load_dotenv(Path(__file__).resolve().parent.parent / ".env")

SECRET_KEY = os.environ["JWT_SECRET_KEY"]
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 24 * 60  # 24 hours (1440 minutes)

password_hasher = PasswordHash.recommended()
DUMMY_HASH = password_hasher.hash("dummy-password")

router = APIRouter(prefix="/auth", tags=["Authentication"])
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")


class Token(BaseModel):
    access_token: str
    token_type: str


class AdminResponse(BaseModel):
    id: UUID
    username: str
    role: str
    is_active: bool


def create_access_token(user_id: UUID) -> str:
    expires = datetime.now(timezone.utc) + timedelta(
        minutes=ACCESS_TOKEN_EXPIRE_MINUTES
    )

    payload = {
        "sub": str(user_id),
        "exp": expires,
    }

    return jwt.encode(
        payload,
        SECRET_KEY,
        algorithm=ALGORITHM,
    )

# Kiểm tra tài khoản và mật khẩu được băm trong PostgreSQL. Nếu hợp lệ, cấp JWT có thời hạn 24 giờ.
@router.post("/login", response_model=Token)
def login(
    form_data: Annotated[
        OAuth2PasswordRequestForm, Depends()
    ],
    db: Annotated[Session, Depends(get_db)],
):
    user = db.scalar(
        select(User).where(
            User.username == form_data.username
        )
    )

    stored_hash = user.password_hash if user else DUMMY_HASH
    password_valid = password_hasher.verify(
        form_data.password,
        stored_hash,
    )

    if (
        user is None
        or not password_valid
        or not user.is_active
        or user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()

    token = create_access_token(user.id)

    return Token(
        access_token=token,
        token_type="bearer",
    )

# Xác minh chữ ký JWT, thời hạn, danh tính và quyền quản trị viên.
def get_current_admin(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired access token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
        user_id = UUID(payload["sub"])
    except (InvalidTokenError, ValueError, TypeError, KeyError):
        raise credentials_error

    user = db.get(User, user_id)

    if user is None:
        raise credentials_error

    if not user.is_active or user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access required",
        )

    return user

# Trả về thông tin tài khoản mà không tiết lộ password_hash.
@router.get("/me", response_model=AdminResponse)
def get_profile(
    admin: Annotated[User, Depends(get_current_admin)],
):
    return admin

# API thử nghiệm để xác nhận chỉ quản trị viên đã xác thực mới được truy cập.
@router.get("/admin-check")
def check_admin(
    admin: Annotated[User, Depends(get_current_admin)],
):
    return {
        "status": "ok",
        "message": "Administrator access granted",
        "username": admin.username,
    }
