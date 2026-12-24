"""第 8 步（持久化底座）：检查数据库连接和表是否就绪。

跑法：  python scripts\\step8_db_check.py
前提：  1. 在 MySQL 里建好库和账号，并把 .env 的 MYSQL_DSN 密码改成真实密码
        2. 执行过  python -m alembic upgrade head
"""

from dotenv import load_dotenv
from sqlalchemy import inspect
from sqlalchemy.engine.url import make_url

from app.persistence.db import dsn_from_env, make_engine

load_dotenv()


def main() -> None:
    url = make_url(dsn_from_env())
    print(f"连接目标：{url.username}@{url.host}:{url.port}/{url.database}")
    engine = make_engine()
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
    except Exception as exc:
        print(f"连接失败：{type(exc).__name__}: {str(exc)[:200]}")
        print("请检查：MySQL 是否启动、账号密码是否与 .env 中 MYSQL_DSN 一致、库是否已创建")
        return
    print("连接成功")
    tables = sorted(inspect(engine).get_table_names())
    print("现有表：", tables or "（空，先执行 python -m alembic upgrade head）")


if __name__ == "__main__":
    main()
