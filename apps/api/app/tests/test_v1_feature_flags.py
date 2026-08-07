from app.config import Settings
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel

from app.v1.feature_flags import (
    FeatureContext,
    FeatureFlag,
    is_feature_enabled,
    resolve_feature_flag,
    set_feature_override,
)


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_live_flags_default_disabled():
    config = settings()
    assert is_feature_enabled(FeatureFlag.RESTRICTED_LIVE, config=config) is False
    assert is_feature_enabled(FeatureFlag.PUBLIC_LIVE, config=config) is False


def test_agent_creation_default_enabled():
    assert is_feature_enabled(FeatureFlag.AGENT_CREATION, config=settings()) is True


def test_global_disable_is_enforced():
    config = settings(agent_creation_enabled=False)
    assert is_feature_enabled(FeatureFlag.AGENT_CREATION, config=config) is False


def test_user_allowlist_can_enable_a_globally_disabled_flag():
    config = settings(
        custom_agents_enabled=False,
        feature_flag_user_allowlists='{"custom_agents_enabled":["user-7"]}',
    )
    context = FeatureContext(user_id="user-7")
    assert is_feature_enabled(FeatureFlag.CUSTOM_AGENTS, context, config=config) is True


def test_agent_allowlist_is_scoped_to_the_matching_agent():
    config = settings(
        restricted_live_enabled=False,
        feature_flag_agent_allowlists='{"restricted_live_enabled":["agent-9"]}',
    )
    assert is_feature_enabled(
        FeatureFlag.RESTRICTED_LIVE,
        FeatureContext(agent_id="agent-9"),
        config=config,
    ) is True
    assert is_feature_enabled(
        FeatureFlag.RESTRICTED_LIVE,
        FeatureContext(agent_id="agent-10"),
        config=config,
    ) is False


def test_malformed_allowlist_fails_closed():
    config = settings(
        agent_network_enabled=False,
        feature_flag_user_allowlists="not-json",
    )
    assert is_feature_enabled(
        FeatureFlag.AGENT_NETWORK,
        FeatureContext(user_id="anyone"),
        config=config,
    ) is False


def test_database_subject_override_has_precedence_and_is_audited():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        set_feature_override(
            session,
            flag=FeatureFlag.AGENT_CREATION,
            subject_type="user",
            subject_id="user-1",
            enabled=False,
            actor_id="admin",
            idempotency_key="flag-override-1",
        )
        assert resolve_feature_flag(
            session,
            FeatureFlag.AGENT_CREATION,
            FeatureContext(user_id="user-1"),
            config=settings(),
        ) is False
        assert resolve_feature_flag(
            session,
            FeatureFlag.AGENT_CREATION,
            FeatureContext(user_id="user-2"),
            config=settings(),
        ) is True


def test_feature_override_replay_survives_a_later_override():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        original = set_feature_override(
            session,
            flag=FeatureFlag.AGENT_CREATION,
            subject_type="global",
            subject_id="*",
            enabled=False,
            actor_id="admin",
            idempotency_key="disable-creation",
        )
        set_feature_override(
            session,
            flag=FeatureFlag.AGENT_CREATION,
            subject_type="global",
            subject_id="*",
            enabled=True,
            actor_id="admin",
            idempotency_key="enable-creation",
        )

        replay = set_feature_override(
            session,
            flag=FeatureFlag.AGENT_CREATION,
            subject_type="global",
            subject_id="*",
            enabled=False,
            actor_id="admin",
            idempotency_key="disable-creation",
        )

        assert replay.id == original.id
        assert replay.enabled is False
        assert resolve_feature_flag(
            session,
            FeatureFlag.AGENT_CREATION,
            config=settings(),
        ) is True
