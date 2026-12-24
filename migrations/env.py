"""Alembic 运行入口：建表脚本怎么拿到数据库地址和表定义。"""

import os
from logging.config import fileConfig

from dotenv import load_dotenv
from alembic import context
from sqlalchemy import engine_from_config, pool

from app.persistence import models  # noqa: F401  导入一次，把所有表注册进 Base.metadata
from app.persistence.db import Base

load_dotenv()

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    url = os.getenv("MYSQL_DSN") or config.get_main_option("sqlalchemy.url")
    if not url:
        raise RuntimeError("缺少 MYSQL_DSN，请在 .env 里配置数据库连接串")
    return url


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL 文本，不连数据库（alembic upgrade head --sql）。"""
    context.configure(
        url=_url(), target_metadata=target_metadata,
        literal_binds=True, dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = _url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
