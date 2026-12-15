import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .db import get_db
from .models import User

_s = get_settings()
_key = _s.encryption_key or base64.urlsafe_b64encode(hashlib.sha256(("fernet:" + _s.secret_key).encode()).digest()).decode()
fernet = Fernet(_key.encode())


def encrypt(text: str) -> str:
    return fernet.encrypt(text.encode()).decode() if text else ""


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return fernet.decrypt(token.encode()).decode()
    except InvalidToken:
        return ""


def encrypt_json(obj) -> str:
    return encrypt(json.dumps(obj))


def decrypt_json(token: str, default=None):
    raw = decrypt(token)
    return json.loads(raw) if raw else default


def create_token(user_id: int) -> str:
    payload = {"sub": str(user_id), "exp": datetime.now(timezone.utc) + timedelta(days=7)}
    return jwt.encode(payload, _s.secret_key, algorithm="HS256")


async def current_user(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Not signed in")
    try:
        data = jwt.decode(auth[7:], _s.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Session expired, sign in again")
    user = await db.get(User, int(data["sub"]))
    if not user:
        raise HTTPException(401, "User not found")
    return user
