"""The emergency-controller ENTRYPOINT module must import (Plan 3 review fix)."""
def test_entrypoint_imports():
    import app.entrypoint as ep
    q = ep.build_quorum({"signer": "signer", "venue": "lighter"})
    assert q.state is not None
    assert callable(ep.main)
