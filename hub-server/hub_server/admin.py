"""管理员用户管理：列表、改角色、删除。

blueprint 内统一校验管理员角色（非 admin 一律 403）；自我保护与
"最后一个管理员"保护在服务层实现。业务错误返回 400 + 中文原因。
"""

from flask import Blueprint, jsonify, request
from sqlalchemy import func, select

from .auth import AuthError, current_user, user_from_access_token
from .extensions import db
from .models import User

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")


class AdminError(Exception):
    """用户管理的业务错误（400 + 中文原因）。"""


def _bearer_user():
    """从请求头解析用户（供 blueprint 的 before_request 使用）。"""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise AuthError("缺少 Authorization: Bearer <access_token>")
    return user_from_access_token(header[len("Bearer "):].strip())


@admin_bp.before_request
def _require_admin():
    from flask import g

    try:
        g.user = _bearer_user()
    except AuthError:
        return jsonify({"error": "unauthorized", "message": "需要登录"}), 401
    if g.user.role != "admin":
        return jsonify({"error": "forbidden", "message": "需要管理员权限"}), 403
    return None


def _user_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _admin_count() -> int:
    count = db.session.scalar(
        select(func.count()).select_from(User).where(User.role == "admin")
    )
    return int(count or 0)


def _is_last_admin(target: User) -> bool:
    # 纵深防御：实际不可达（"另一管理员"存在时目标就不是最后一个；
    # 改/删自己已在前面拦截），保留以防未来新增操作路径。
    return target.role == "admin" and _admin_count() == 1


@admin_bp.get("/users")
def list_users():
    users = db.session.scalars(select(User).order_by(User.id)).all()
    return jsonify([_user_dict(u) for u in users])


@admin_bp.patch("/users/<int:user_id>/role")
def change_role(user_id: int):
    body = request.get_json(silent=True) or {}
    role = body.get("role")
    if role not in ("user", "admin"):
        return jsonify({"error": "invalid_request", "message": "role 只能是 user 或 admin"}), 400
    me = current_user()
    target = db.session.get(User, user_id)
    if target is None:
        return jsonify({"error": "not_found", "message": "用户不存在"}), 404
    if target.id == me.id:
        return jsonify({"error": "invalid_request", "message": "不能修改自己的角色"}), 400
    if target.role == "admin" and role == "user" and _is_last_admin(target):
        return jsonify({"error": "invalid_request", "message": "至少保留一个管理员"}), 400
    target.role = role
    db.session.commit()
    return jsonify(_user_dict(target))


@admin_bp.delete("/users/<int:user_id>")
def delete_user(user_id: int):
    me = current_user()
    target = db.session.get(User, user_id)
    if target is None:
        return jsonify({"error": "not_found", "message": "用户不存在"}), 404
    if target.id == me.id:
        return jsonify({"error": "invalid_request", "message": "不能删除自己"}), 400
    if _is_last_admin(target):
        return jsonify({"error": "invalid_request", "message": "至少保留一个管理员"}), 400
    db.session.delete(target)
    db.session.commit()
    return jsonify({"deleted": user_id})
