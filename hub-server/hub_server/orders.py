"""订单工具：数据在 PostgreSQL 里，按当前登录用户隔离。"""

from sqlalchemy import select

from .auth import current_user
from .extensions import get_session_factory
from .models import Order
from .tools import ToolError, tool

_STATUSES = ("pending", "paid", "shipped")


@tool(description="创建一笔订单，归属当前登录用户。status 可选 pending/paid/shipped，默认 pending")
async def create_order(amount: float, status: str = "pending") -> dict:
    if status not in _STATUSES:
        raise ToolError(f"status 只能是 {'/'.join(_STATUSES)}")
    if amount <= 0:
        raise ToolError("amount 必须大于 0")
    user = current_user()
    async with get_session_factory()() as session:
        order = Order(owner_id=user.id, amount=amount, status=status)
        session.add(order)
        await session.commit()
        return order.as_dict()


@tool(
    description="查询订单列表：普通用户只能看到自己的订单，管理员能看到所有人的。status 留空表示全部"
)
async def list_orders(status: str = "", limit: int = 10) -> list:
    if status and status not in _STATUSES:
        raise ToolError(f"status 只能是 {'/'.join(_STATUSES)}")
    user = current_user()
    query = select(Order).order_by(Order.id.desc()).limit(limit)
    if user.role != "admin":
        query = query.where(Order.owner_id == user.id)
    if status:
        query = query.where(Order.status == status)
    async with get_session_factory()() as session:
        orders = (await session.scalars(query)).all()
        return [order.as_dict() for order in orders]


@tool(description="按订单号查询订单详情。只能查自己的订单（管理员除外），查不到时返回错误")
async def query_order(order_id: int) -> dict:
    user = current_user()
    async with get_session_factory()() as session:
        order = await session.get(Order, order_id)
        if order is None or (order.owner_id != user.id and user.role != "admin"):
            raise ToolError(f"订单不存在: {order_id}")
        return order.as_dict()


@tool(description="计算两个数之和")
async def add(a: float, b: float) -> float:
    return a + b
