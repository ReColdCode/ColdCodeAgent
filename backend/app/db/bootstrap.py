from __future__ import annotations

import pymysql
from pymysql.err import OperationalError

from app.core.config import settings


def ensure_mysql_database_exists() -> None:
    if settings.database_type != "mysql" or settings.database_url:
        return

    try:
      conn = pymysql.connect(
          host=settings.database_host,
          port=settings.database_port,
          user=settings.database_user,
          password=settings.database_password,
          charset="utf8mb4",
          autocommit=True,
      )
      with conn.cursor() as cur:
          cur.execute(
              f"CREATE DATABASE IF NOT EXISTS `{settings.database_name}` "
              "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
          )
      conn.close()
      return
    except OperationalError as exc:
      if _database_is_accessible():
          return
      raise RuntimeError(
          "CodeAgent cannot initialize its MySQL database. Create and grant the "
          "dedicated database with an admin account:\n\n"
          f"CREATE DATABASE IF NOT EXISTS {settings.database_name} "
          "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
          f"GRANT ALL PRIVILEGES ON {settings.database_name}.* "
          f"TO '{settings.database_user}'@'localhost';\n"
          "FLUSH PRIVILEGES;\n"
      ) from exc


def _database_is_accessible() -> bool:
    try:
        conn = pymysql.connect(
            host=settings.database_host,
            port=settings.database_port,
            user=settings.database_user,
            password=settings.database_password,
            database=settings.database_name,
            charset="utf8mb4",
        )
        conn.close()
        return True
    except OperationalError:
        return False
