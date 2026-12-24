"""数据库连接：把"怎么连库"收在一处。

正式环境用 MySQL（.env 里的 MYSQL_DSN），单测用 SQLite 内存库。
SQLAlchemy 让同一套表模型和仓储代码跑在两种库上 —— 测试不用等 MySQL。
"""

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    """所有表模型的父类。Alembic 靠 Base.metadata 知道有哪些表要建。"""


def dsn_from_env() -> str:
    dsn = os.getenv("MYSQL_DSN", "")
    if not dsn:
        raise RuntimeError("缺少 MYSQL_DSN，请先复制 .env.example 为 .env")
    return dsn


def make_engine(dsn: str | None = None) -> Engine:
    url = dsn or dsn_from_env()
    kwargs: dict = {"pool_pre_ping": True}   # 连接空闲太久被 MySQL 掐断时自动重连
    if url.startswith("sqlite"):
        # FastAPI 的同步接口在线程池里跑，SQLite 默认不许跨线程用同一个连接
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)
