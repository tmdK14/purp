"""The emergency-gateway ENTRYPOINT module must import (Plan 3 review fix)."""
def test_entrypoint_imports(monkeypatch):
    monkeypatch.setenv("PURP_EMERGENCY_GATEWAY_TOKEN", "t")
    import app.entrypoint as ep
    class _C:
        def halt(self, **k): return {}
        def revoke_credential(self, **k): return {}
        def incident_status(self, **k): return {}
        def exposure_status(self, **k): return {}
    gw = ep.build_gateway(_C())
    assert gw is not None
    assert callable(ep.main)
