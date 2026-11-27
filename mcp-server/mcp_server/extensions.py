"""Flask 扩展实例：models 与 app 都从这里导入同一个 db。"""

from flask_sqlalchemy import SQLAlchemy

# expire_on_commit=False：提交后对象属性仍可读，工具结果序列化不需要重新查询
db = SQLAlchemy(session_options={"expire_on_commit": False})
