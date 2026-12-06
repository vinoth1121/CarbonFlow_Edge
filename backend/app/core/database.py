
"""
CarbonFlow-Edge database configuration.

Modes:
- local: existing Ubuntu/FastAPI configuration
- kubernetes: restricted in-cluster controller
"""

import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker


MODE = os.getenv("CARBONFLOW_RUNTIME_MODE", "local")

if MODE == "local":
    db_user = "carbonflow_app"
    db_host = "localhost"
    db_port = 3306

    password_file = (
        Path.home()
        / ".config"
        / "carbonflow-edge"
        / "mysql-app-password"
    )

elif MODE == "kubernetes":
    db_user = "carbonflow_controller"
    db_host = os.getenv("CARBONFLOW_DB_HOST", "10.42.0.1")
    db_port = int(os.getenv("CARBONFLOW_DB_PORT", "13306"))

    password_file = Path(
        os.getenv(
            "CARBONFLOW_DB_PASSWORD_FILE",
            "/run/secrets/carbonflow/mysql-password",
        )
    )

else:
    raise ValueError(f"Unsupported database mode: {MODE}")


password = password_file.read_text(encoding="utf-8").strip()

if not password:
    raise ValueError("Database password file is empty.")


DATABASE_URL = URL.create(
    drivername="mysql+pymysql",
    username=db_user,
    password=password,
    host=db_host,
    port=db_port,
    database="carbonflow",
)


connect_args = {"connect_timeout": 5}

if MODE == "kubernetes":
    ca_file = os.getenv("CARBONFLOW_DB_CA_FILE")

    if not ca_file or not Path(ca_file).is_file():
        raise ValueError(
            "Kubernetes mode requires a trusted MySQL CA file."
        )

    connect_args.update(
        ssl_ca=ca_file,
        ssl_verify_cert=True,
        ssl_verify_identity=True,
    )


engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    connect_args=connect_args,
)


SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


def get_db():
    """Provide a database session to FastAPI endpoints."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
