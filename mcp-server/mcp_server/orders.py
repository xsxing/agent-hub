"""订单工具：数据在 SQLite 里，按当前登录用户隔离。"""

from .auth import current_user
from .db import get_db
from .tools import ToolError, tool

_STATUSES = ("pending", "paid", "shipped")


@tool(description="创建一笔订单，归属当前登录用户。status 可选 pending/paid/shipped，默认 pending")
def create_order(amount: float, status: str = "pending") -> dict:
    if status not in _STATUSES:
        raise ToolError(f"status 只能是 {'/'.join(_STATUSES)}")
    if amount <= 0:
        raise ToolError("amount 必须大于 0")
    user = current_user()
    db = get_db()
    cur = db.execute("INSERT INTO orders (owner_id, amount, status) VALUES (?, ?, ?)",
                     (user["id"], amount, status))
    db.commit()
    return db.execute("SELECT * FROM orders WHERE id = ?", (cur.lastrowid,)).fetchone()


@tool(description="查询订单列表：普通用户只能看到自己的订单，管理员能看到所有人的。status 留空表示全部")
def list_orders(status: str = "", limit: int = 10) -> list:
    if status and status not in _STATUSES:
        raise ToolError(f"status 只能是 {'/'.join(_STATUSES)}")
    user = current_user()
    clauses, params = [], []
    if user["role"] != "admin":
        clauses.append("owner_id = ?")
        params.append(user["id"])
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = get_db().execute(f"SELECT * FROM orders {where} ORDER BY id DESC LIMIT ?", (*params, limit))
    return rows.fetchall()


@tool(description="按订单号查询订单详情。只能查自己的订单（管理员除外），查不到时返回错误")
def query_order(order_id: int) -> dict:
    user = current_user()
    order = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None or (order["owner_id"] != user["id"] and user["role"] != "admin"):
        raise ToolError(f"订单不存在: {order_id}")
    return order


@tool(description="计算两个数之和")
def add(a: float, b: float) -> float:
    return a + b
