"""The signer container ENTRYPOINT module must import (Plan 3 review fix)."""
def test_entrypoint_imports_and_defaults_kms_fail_closed(monkeypatch):
    monkeypatch.delenv("PURP_SIGNER_KMS_KEY", raising=False)
    import app.entrypoint as ep
    from app.kms import UnavailableKmsPort
    assert isinstance(ep.build_kms(), UnavailableKmsPort)  # no key -> fail closed
    assert callable(ep.main)
