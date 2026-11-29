"""Flask-SQLAlchemy 实例：Agent Runtime数据库的唯一入口。

models 与 app 都从这里导入同一个实例；session_options 关闭 expire_on_commit，
commit 后对象属性仍可读取（历史函数返回 dict 前不用再 refresh）。
"""

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy(session_options={"expire_on_commit": False})
