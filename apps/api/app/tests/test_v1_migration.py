import os
import sqlite3
import subprocess
import sys
from pathlib import Path


API_ROOT = Path(__file__).resolve().parents[2]
PRE_V1_REVISION = "05b07bf55341"


def alembic(database: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )


def tables(database: Path) -> set[str]:
    with sqlite3.connect(database) as connection:
        return {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


def test_v1_migration_up_down_and_up_again(tmp_path):
    database = tmp_path / "migration.db"

    alembic(database, "upgrade", "head")
    assert {"vaults", "trade_intents", "agent_api_keys"} <= tables(database)

    alembic(database, "downgrade", PRE_V1_REVISION)
    assert "strategy_agents" in tables(database)
    assert "vaults" not in tables(database)

    alembic(database, "upgrade", "head")
    assert {"vaults", "trade_intents", "agent_api_keys"} <= tables(database)
