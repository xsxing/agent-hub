"""用户系统与 JWT 认证。

- 密码用 bcrypt 哈希后入库，不保存明文
- access token：JWT（HS256），短效，服务端不存状态、直接验签
- refresh token：随机串，库里只存 SHA-256 哈希；每次使用都会轮换，可撤销
"""

import datetime as dt
import hashlib
import secrets
import sqlite3

import bcrypt
import jwt
from flask import Blueprint, Response, current_app, g, jsonify, request

from .db import get_db

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")

ISSUER = "mcp-demo-server"
ACCESS_TTL = dt.timedelta(minutes=30)
REFRESH_TTL = dt.timedelta(days=14)


class AuthError(Exception):
    """请求未通过认证。"""


class ValidationError(ValueError):
    """请求参数不合法。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ---------- 密码 ----------

_DUMMY_HASH = None


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:  # 口令超过 72 字节或哈希格式异常
        return False


def validate_credentials(username: str, password: str):
    allowed = set("._-")
    if not (3 <= len(username) <= 32) or not all(c.isalnum() or c in allowed for c in username):
        raise ValidationError("用户名需为 3-32 位字母、数字或 . _ -")
    size = len(password.encode("utf-8"))
    if size < 8:
        raise ValidationError("密码至少 8 个字节")
    if size > 72:
        raise ValidationError("密码不能超过 72 个字节")


# ---------- 用户 ----------

def create_user(username: str, password: str):
    db = get_db()
    # 第一个注册的用户是管理员，其余都是普通用户
    role = "user" if db.execute("SELECT 1 FROM users LIMIT 1").fetchone() else "admin"
    password_hash = hash_password(password)
    try:
        db.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                   (username, password_hash, role))
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        raise ValidationError("用户名已被占用", status=409) from None
    return db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def authenticate(username: str, password: str):
    global _DUMMY_HASH
    row = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if row is None:
        # 用户不存在时也算一次哈希，避免通过响应时间探测用户名是否存在
        _DUMMY_HASH = _DUMMY_HASH or hash_password("not-a-real-password")
        verify_password(password, _DUMMY_HASH)
        return None
    return row if verify_password(password, row["password_hash"]) else None


# ---------- access token ----------

def issue_access_token(user) -> str:
    now = _now()
    payload = {
        "iss": ISSUER,
        "sub": str(user["id"]),
        "role": user["role"],
        "iat": now,
        "exp": now + ACCESS_TTL,
        "jti": secrets.token_hex(8),  # 令牌唯一编号，同一秒内签发的令牌也不相同
    }
    return jwt.encode(payload, current_app.config["JWT_SECRET"], algorithm="HS256",
                      headers={"typ": "at+jwt"})


def user_from_access_token(token: str):
    """验签并检查过期，再回库确认用户仍然存在。"""
    try:
        payload = jwt.decode(
            token, current_app.config["JWT_SECRET"], algorithms=["HS256"], issuer=ISSUER,
            options={"require": ["exp", "iat", "sub"]},
        )
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, ValueError, TypeError, KeyError) as e:
        raise AuthError(f"access token 无效: {type(e).__name__}") from None
    user = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        raise AuthError("用户不存在")
    return user


def _bearer_token() -> str:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise AuthError("缺少 Authorization: Bearer <access_token>")
    return header[len("Bearer "):].strip()


def current_user():
    """当前已登录用户（由 /mcp 入口验签后写入 g）。"""
    user = g.get("user")
    if user is None:
        raise AuthError("需要登录")
    return user


# ---------- refresh token ----------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_refresh_token(user_id: int) -> str:
    raw = secrets.token_urlsafe(48)
    db = get_db()
    # 顺手清理该用户已过期的 refresh token
    db.execute("DELETE FROM refresh_tokens WHERE user_id = ? AND expires_at < ?",
               (user_id, _now().isoformat()))
    db.execute("INSERT INTO refresh_tokens (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
               (_hash(raw), user_id, (_now() + REFRESH_TTL).isoformat()))
    db.commit()
    return raw


def _token_response(user) -> dict:
    return {
        "access_token": issue_access_token(user),
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
        "refresh_token": issue_refresh_token(user["id"]),
        "user": {"id": user["id"], "username": user["username"], "role": user["role"]},
    }


def _json_body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("请求体必须是 JSON 对象")
    return data


# ---------- 路由 ----------

@auth_bp.post("/register")
def register():
    data = _json_body()
    username, password = data.get("username"), data.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise ValidationError("需要字符串类型的 username 和 password")
    validate_credentials(username, password)
    user = create_user(username, password)
    return jsonify({"id": user["id"], "username": user["username"], "role": user["role"]}), 201


@auth_bp.post("/login")
def login():
    data = _json_body()
    user = authenticate(data.get("username"), data.get("password")) \
        if isinstance(data.get("username"), str) and isinstance(data.get("password"), str) else None
    if user is None:
        raise AuthError("用户名或密码错误")
    return jsonify(_token_response(user))


@auth_bp.post("/refresh")
def refresh():
    raw = _json_body().get("refresh_token")
    if not isinstance(raw, str):
        raise ValidationError("需要字符串类型的 refresh_token")
    db = get_db()
    row = db.execute("SELECT * FROM refresh_tokens WHERE token_hash = ?", (_hash(raw),)).fetchone()
    if row is not None:
        db.execute("DELETE FROM refresh_tokens WHERE token_hash = ?", (_hash(raw),))  # 用一次就换新的
        db.commit()
    if row is None or row["expires_at"] <= _now().isoformat():
        raise AuthError("refresh token 无效或已过期")
    user = db.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
    if user is None:
        raise AuthError("用户不存在")
    return jsonify(_token_response(user))


@auth_bp.post("/logout")
def logout():
    raw = _json_body().get("refresh_token")
    db = get_db()
    if isinstance(raw, str):
        db.execute("DELETE FROM refresh_tokens WHERE token_hash = ?", (_hash(raw),))
        db.commit()
    return Response(status=204)


@auth_bp.get("/me")
def me():
    user = user_from_access_token(_bearer_token())
    return jsonify({"id": user["id"], "username": user["username"], "role": user["role"]})


@auth_bp.errorhandler(ValidationError)
def _invalid(_e):
    return jsonify({"error": "invalid_request", "message": str(_e)}), _e.status


@auth_bp.errorhandler(AuthError)
def _unauthorized(e):
    response = jsonify({"error": "unauthorized", "message": str(e)})
    response.status_code = 401
    response.headers["WWW-Authenticate"] = 'Bearer realm="mcp-demo"'
    return response
