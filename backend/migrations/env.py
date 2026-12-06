
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import URL

from backend.app.models.base import Base


# ==================================================
# 1. SQLALCHEMY MODEL REGISTRATION
# ==================================================

from backend.app.models.workload import Workload

from backend.app.models.workload_run import WorkloadRun

from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.models.scheduling_decision import (
    SchedulingDecision,
)


# ==================================================
# 2. ALEMBIC CONFIGURATION
# ==================================================

config = context.config

if config.config_file_name is not None:

    fileConfig(config.config_file_name)


# Register all database model metadata.

target_metadata = Base.metadata


# ==================================================
# 3. SECURE MIGRATION DATABASE CONNECTION
# ==================================================

def get_database_url():

    """
    Build the migration database URL securely.

    Uses the dedicated migration account and
    the existing local password file.
    """

    password_file = (

        Path.home()

        / ".config"

        / "carbonflow-edge"

        / "mysql-migrator-password"
    )

    password = password_file.read_text(

        encoding="utf-8"

    ).strip()

    if not password:

        raise RuntimeError(
            "MySQL migration password is empty."
        )

    return URL.create(

        drivername="mysql+pymysql",

        username="carbonflow_migrator",

        password=password,

        host="localhost",

        port=3306,

        database="carbonflow",
    )


# ==================================================
# 4. OFFLINE MIGRATION
# ==================================================

def run_migrations_offline():

    """
    Generate SQL without connecting to the database.
    """

    database_url = get_database_url()

    context.configure(

        url=database_url.render_as_string(
            hide_password=False
        ),

        target_metadata=target_metadata,

        literal_binds=True,

        dialect_opts={
            "paramstyle": "named",
        },

        compare_type=True,
    )

    with context.begin_transaction():

        context.run_migrations()


# ==================================================
# 5. ONLINE MIGRATION
# ==================================================

def run_migrations_online():

    """
    Run migrations using the MySQL connection.
    """

    engine = create_engine(

        get_database_url(),

        poolclass=pool.NullPool,
    )

    try:

        with engine.connect() as connection:

            context.configure(

                connection=connection,

                target_metadata=target_metadata,

                compare_type=True,
            )

            with context.begin_transaction():

                context.run_migrations()

    finally:

        engine.dispose()


# ==================================================
# 6. MIGRATION ENTRY POINT
# ==================================================

if context.is_offline_mode():

    run_migrations_offline()

else:

    run_migrations_online()
