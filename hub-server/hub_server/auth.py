"""用户系统与 JWT 认证（FastAPI APIRouter + 异步会话）。

- 密码用 bcrypt 哈希后入库，不保存明文；bcrypt 是同步库，走线程池执行。
- access token：JWT（HS256），短效，服务端不存状态、直接验签。
- refresh token：随机串，库里只存 SHA-256 哈希；每次使用都会轮换，可撤销。
- 当前用户对 REST 走 :func:`get_current_user` 依赖，对 MCP 走 ContextVar
  （由 ASGI 鉴权中间件写入），工具函数统一通过 :func:`current_user` 读取。
- 业务错误统一 ``HTTPException(status, detail={"code", "message"})``。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
from contextvars import ContextVar, Token
from dataclasses import dataclass

import bcrypt
import jwt
from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from .errors import forbidden, invalid_request, unauthorized
from .extensions import get_session
from .models import RefreshToken, User
from .settings import get_jwt_secret

router = APIRouter(prefix="/api/auth", tags=["auth"])

ISSUER = "hub-server"
ACCESS_TTL = dt.timedelta(minutes=30)
REFRESH_TTL = dt.timedelta(days=14)

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class CurrentUser:
    """当前登录用户的轻量快照，供 MCP 工具与资源使用。"""

    id: int
    username: str
    role: str

    @classmethod
    def from_user(cls, user: User) -> CurrentUser:
        return cls(id=user.id, username=user.username, role=user.role)


_current_user_var: ContextVar[CurrentUser | None] = ContextVar(
    "hub_server_current_user", default=None
)


def set_current_user(user: CurrentUser) -> Token[CurrentUser | None]:
    return _current_user_var.set(user)


def reset_current_user(token: Token[CurrentUser | None]) -> None:
    _current_user_var.reset(token)


def peek_current_user() -> CurrentUser | None:
    return _current_user_var.get()


def current_user() -> CurrentUser:
    """当前已登录用户；未登录时抛 401。"""
    user = _current_user_var.get()
    if user is None:
        raise unauthorized("需要登录")
    return user


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


# ---------- 密码 ----------


_DUMMY_HASH: str | None = None


def _hash_password_sync(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def _verify_password_sync(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:  # 口令超过 72 字节或哈希格式异常
        return False


async def hash_password(password: str) -> str:
    return await run_in_threadpool(_hash_password_sync, password)


async def verify_password(password: str, password_hash: str) -> bool:
    return await run_in_threadpool(_verify_password_sync, password, password_hash)


def validate_credentials(username: str, password: str) -> None:
    allowed = set("._-")
    if not (3 <= len(username) <= 32) or not all(c.isalnum() or c in allowed for c in username):
        raise invalid_request("用户名需为 3-32 位字母、数字或 . _ -")
    size = len(password.encode("utf-8"))
    if size < 8:
        raise invalid_request("密码至少 8 个字节")
    if size > 72:
        raise invalid_request("密码不能超过 72 个字节")


# ---------- 用户 ----------


async def create_user(session: AsyncSession, username: str, password: str) -> User:
    # 第一个注册的用户是管理员，其余都是普通用户
    role = "user" if await session.scalar(select(User).limit(1)) else "admin"
    try:
        user = User(username=username, password_hash=await hash_password(password), role=role)
        session.add(user)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise invalid_request("用户名已被占用", status_code=409) from None
    return user


async def authenticate(session: AsyncSession, username: str, password: str) -> User | None:
    global _DUMMY_HASH
    user = await session.scalar(select(User).where(User.username == username))
    if user is None:
        # 用户不存在时也算一次哈希，避免通过响应时间探测用户名是否存在
        if _DUMMY_HASH is None:
            _DUMMY_HASH = await hash_password("not-a-real-password")
        await verify_password(password, _DUMMY_HASH)
        return None
    return user if await verify_password(password, user.password_hash) else None


# ---------- access token ----------


def issue_access_token(user: User) -> str:
    now = _now()
    payload = {
        "iss": ISSUER,
        "sub": str(user.id),
        "role": user.role,
        "iat": now,
        "exp": now + ACCESS_TTL,
        "jti": secrets.token_hex(8),  # 令牌唯一编号，同一秒内签发的令牌也不相同
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm="HS256", headers={"typ": "at+jwt"})


async def user_from_access_token(token: str, session: AsyncSession) -> User:
    """验签并检查过期，再回库确认用户仍然存在。"""
    try:
        payload = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=["HS256"],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub"]},
        )
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, ValueError, TypeError, KeyError) as e:
        raise unauthorized(f"access token 无效: {type(e).__name__}") from None
    user = await session.get(User, user_id)
    if user is None:
        raise unauthorized("用户不存在")
    return user


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
) -> User:
    """FastAPI 鉴权依赖：解析 Bearer 令牌、加载用户并注入上下文。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized("缺少 Authorization: Bearer <access_token>")
    user = await user_from_access_token(credentials.credentials, session)
    request.state.user = user
    set_current_user(CurrentUser.from_user(user))
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise forbidden("需要管理员权限")
    return user


# ---------- refresh token ----------


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def issue_refresh_token(session: AsyncSession, user_id: int) -> str:
    raw = secrets.token_urlsafe(48)
    # 顺手清理该用户已过期的 refresh token
    await session.execute(
        delete(RefreshToken).where(
            RefreshToken.user_id == user_id, RefreshToken.expires_at < _now()
        )
    )
    session.add(
        RefreshToken(token_hash=_hash(raw), user_id=user_id, expires_at=_now() + REFRESH_TTL)
    )
    await session.commit()
    return raw


async def _token_response(session: AsyncSession, user: User) -> dict:
    return {
        "access_token": issue_access_token(user),
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
        "refresh_token": await issue_refresh_token(session, user.id),
        "user": {"id": user.id, "username": user.username, "role": user.role},
    }


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise invalid_request("请求体必须是 JSON 对象") from None
    if not isinstance(data, dict):
        raise invalid_request("请求体必须是 JSON 对象")
    return data


# ---------- 路由 ----------


@router.post("/register", status_code=201)
async def register(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    data = await _json_body(request)
    username, password = data.get("username"), data.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise invalid_request("需要字符串类型的 username 和 password")
    validate_credentials(username, password)
    user = await create_user(session, username, password)
    return {"id": user.id, "username": user.username, "role": user.role}


@router.post("/login")
async def login(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    data = await _json_body(request)
    username = data.get("username")
    password = data.get("password")
    user = (
        await authenticate(session, username, password)
        if isinstance(username, str) and isinstance(password, str)
        else None
    )
    if user is None:
        raise unauthorized("用户名或密码错误")
    return await _token_response(session, user)


@router.post("/refresh")
async def refresh(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    raw = (await _json_body(request)).get("refresh_token")
    if not isinstance(raw, str):
        raise invalid_request("需要字符串类型的 refresh_token")
    token_hash = _hash(raw)
    row = await session.get(RefreshToken, token_hash)
    if row is not None:
        await session.delete(row)  # 用一次就换新的
        await session.commit()
    if row is None or row.expires_at <= _now():
        raise unauthorized("refresh token 无效或已过期")
    user = await session.get(User, row.user_id)
    if user is None:
        raise unauthorized("用户不存在")
    return await _token_response(session, user)


@router.post("/background-token", status_code=201)
async def background_token(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """为后台自动化资源（定时任务/Webhook/批次）签发独立 refresh token。

    不消费调用方现有的 refresh token；每个资源持有一份独立凭证，刷新时互不影响。
    """
    raw = await issue_refresh_token(session, user.id)
    return {
        "refresh_token": raw,
        "expires_in": int(REFRESH_TTL.total_seconds()),
    }


@router.post("/logout", status_code=204)
async def logout(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    data = await _json_body(request)
    raw = data.get("refresh_token")
    if isinstance(raw, str):
        await session.execute(delete(RefreshToken).where(RefreshToken.token_hash == _hash(raw)))
        await session.commit()
    return Response(status_code=204)


@router.get("/me")
async def me(user: User = Depends(get_current_user)) -> dict:
    return {"id": user.id, "username": user.username, "role": user.role}
