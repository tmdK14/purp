from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app import database


def test_fill_aware_schema_upgrades_existing_snapshot_tables(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    # Minimal released shapes: create_all will not alter these, so ensure_schema
    # must add every new column while also creating the new event tables.
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE paper_vault_snapshots (id INTEGER PRIMARY KEY, gross_nav FLOAT)"
        ))
        connection.execute(text(
            "CREATE TABLE wallet_position_snapshots (id INTEGER PRIMARY KEY)"
        ))
        connection.execute(text(
            "CREATE TABLE wallet_scores (id INTEGER PRIMARY KEY)"
        ))
        connection.execute(text(
            "CREATE TABLE wallet_cohorts (id INTEGER PRIMARY KEY)"
        ))
        connection.execute(text(
            "CREATE TABLE wallet_fill_events (id INTEGER PRIMARY KEY)"
        ))
    monkeypatch.setattr(database, "engine", engine)
    database.init_db(max_attempts=1)

    schema = inspect(engine)
    assert {"wallet_trade_episodes", "wallet_coin_scores"} <= set(schema.get_table_names())
    assert {"confidence_low", "model_version", "independent_clusters"} <= {
        column["name"] for column in schema.get_columns("paper_vault_snapshots")
    }
    assert {"copyability_score", "completed_episodes"} <= {
        column["name"] for column in schema.get_columns("wallet_scores")
    }
    assert "forward_eligible" in {
        column["name"] for column in schema.get_columns("wallet_fill_events")
    }
