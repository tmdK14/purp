"""Direct unit tests for the durable envelope custody module (app.custody).

These exercise the fail-closed invariants WITHOUT the HTTP layer: create/load
round-trips, the "plaintext private key never hits disk" guarantee, wrong-KEK and
corruption failing closed, exclusive-create (no overwrite), and the factory /
status helpers. A fixed 32-byte hex KEK and a tmp_path volume keep them
deterministic and hermetic.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

import pytest  # noqa: E402

from app import custody  # noqa: E402

# Two distinct, fixed 32-byte KEKs (64-hex). Never real values.
KEK_A = "11" * 32
KEK_B = "22" * 32

# A recognizable plaintext private key that must NEVER appear on disk.
PRIVATE = "0xPRIVATE-CUSTODY-UNIT-DO-NOT-LEAK-deadbeef01234567"
PUBLIC = "0xPUBLIC-035de46c44b0000000000000000000000000abcd"


def _store(tmp_path, kek=KEK_A):
    return custody.EnvelopeKeyStore(str(tmp_path), kek)


def _slot():
    return custody.Slot(account_index=5, api_key_index=0)


def test_create_then_load_public_matches(tmp_path):
    store = _store(tmp_path)
    slot = _slot()
    created = store.create(slot, private_key=PRIVATE, public_key=PUBLIC)
    loaded = store.load_public(slot)
    assert loaded is not None
    assert loaded.public_key == PUBLIC == created.public_key
    assert loaded.fingerprint == created.fingerprint
    # Fingerprint is the documented sha256(public)[:16].
    import hashlib

    assert loaded.fingerprint == hashlib.sha256(PUBLIC.encode()).hexdigest()[:16]


def test_load_public_none_when_absent(tmp_path):
    store = _store(tmp_path)
    assert store.load_public(_slot()) is None


def test_load_secret_round_trips_exact_private_key(tmp_path):
    store = _store(tmp_path)
    slot = _slot()
    store.create(slot, private_key=PRIVATE, public_key=PUBLIC)
    assert store.load_secret(slot) == PRIVATE


def test_plaintext_private_key_absent_from_disk(tmp_path):
    store = _store(tmp_path)
    slot = _slot()
    store.create(slot, private_key=PRIVATE, public_key=PUBLIC)
    path = tmp_path / slot.filename()
    raw_bytes = path.read_bytes()
    # The plaintext private key (bytes AND utf-8) must never appear on disk.
    assert PRIVATE.encode("utf-8") not in raw_bytes
    assert PRIVATE not in raw_bytes.decode("utf-8", errors="ignore")
    # The public key IS stored in the clear (safe, non-secret).
    assert PUBLIC.encode("utf-8") in raw_bytes


def test_wrong_kek_cannot_load_secret(tmp_path):
    _store(tmp_path, KEK_A).create(_slot(), private_key=PRIVATE, public_key=PUBLIC)
    # A second store on the SAME dir but a DIFFERENT KEK must fail closed.
    other = _store(tmp_path, KEK_B)
    with pytest.raises(custody.CustodyError):
        other.load_secret(_slot())


def test_wrong_kek_load_public_fails_closed(tmp_path):
    _store(tmp_path, KEK_A).create(_slot(), private_key=PRIVATE, public_key=PUBLIC)
    other = _store(tmp_path, KEK_B)
    # The record carries a kek_id header, so even reading public material under a
    # different KEK fails closed rather than silently returning it.
    with pytest.raises(custody.CustodyError):
        other.load_public(_slot())


def test_corrupted_ciphertext_fails_closed(tmp_path):
    store = _store(tmp_path)
    slot = _slot()
    store.create(slot, private_key=PRIVATE, public_key=PUBLIC)
    path = tmp_path / slot.filename()
    record = json.loads(path.read_text(encoding="utf-8"))
    # Flip a byte inside the secret ciphertext (base64) so GCM auth fails.
    ct = record["secret"]["ciphertext"]
    flipped = ("A" if ct[0] != "A" else "B") + ct[1:]
    record["secret"]["ciphertext"] = flipped
    path.write_text(json.dumps(record, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    with pytest.raises(custody.CustodyError):
        store.load_secret(slot)


def test_truncated_secret_fails_closed(tmp_path):
    store = _store(tmp_path)
    slot = _slot()
    store.create(slot, private_key=PRIVATE, public_key=PUBLIC)
    path = tmp_path / slot.filename()
    record = json.loads(path.read_text(encoding="utf-8"))
    ct = record["secret"]["ciphertext"]
    record["secret"]["ciphertext"] = ct[: max(0, len(ct) - 8)]  # truncate
    path.write_text(json.dumps(record, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    with pytest.raises(custody.CustodyError):
        store.load_secret(slot)


def test_duplicate_create_fails_closed_and_original_intact(tmp_path):
    store = _store(tmp_path)
    slot = _slot()
    store.create(slot, private_key=PRIVATE, public_key=PUBLIC)
    path = tmp_path / slot.filename()
    original = path.read_bytes()
    # A second create for the SAME slot must refuse (no overwrite, no second file).
    with pytest.raises(custody.CustodyError):
        store.create(slot, private_key="0xDIFFERENT-PRIV", public_key="0xDIFFERENT-PUB")
    # Exactly one record file, byte-identical to the first write, secret intact.
    files = [p for p in tmp_path.glob("apikey-*.json")]
    assert len(files) == 1
    assert path.read_bytes() == original
    assert store.load_secret(slot) == PRIVATE


def test_build_key_store_missing_dir_fails_closed(monkeypatch, tmp_path):
    missing = tmp_path / "does-not-exist"
    monkeypatch.setenv(custody.ENV_CUSTODY_DIR, str(missing))
    monkeypatch.setenv(custody.ENV_MASTER_KEK, KEK_A)
    with pytest.raises(custody.CustodyError):
        custody.build_key_store()


def test_build_key_store_unconfigured_dir_fails_closed(monkeypatch):
    monkeypatch.delenv(custody.ENV_CUSTODY_DIR, raising=False)
    monkeypatch.setenv(custody.ENV_MASTER_KEK, KEK_A)
    with pytest.raises(custody.CustodyError):
        custody.build_key_store()


def test_build_key_store_missing_kek_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv(custody.ENV_CUSTODY_DIR, str(tmp_path))
    monkeypatch.delenv(custody.ENV_MASTER_KEK, raising=False)
    with pytest.raises(custody.CustodyError):
        custody.build_key_store()


def test_build_key_store_short_kek_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv(custody.ENV_CUSTODY_DIR, str(tmp_path))
    monkeypatch.setenv(custody.ENV_MASTER_KEK, "abcd")  # far too short
    with pytest.raises(custody.CustodyError):
        custody.build_key_store()


def test_direct_construct_short_kek_fails_closed(tmp_path):
    with pytest.raises(custody.CustodyError):
        custody.EnvelopeKeyStore(str(tmp_path), "00")


def test_custody_status_reflects_presence(monkeypatch, tmp_path):
    # No volume, no KEK -> everything false.
    monkeypatch.delenv(custody.ENV_CUSTODY_DIR, raising=False)
    monkeypatch.delenv(custody.ENV_MASTER_KEK, raising=False)
    s = custody.custody_status()
    assert s.volume_present is False
    assert s.kek_present is False
    assert s.kek_id is None
    assert s.encrypted_key_present is False

    # Volume + KEK present, but no record yet.
    monkeypatch.setenv(custody.ENV_CUSTODY_DIR, str(tmp_path))
    monkeypatch.setenv(custody.ENV_MASTER_KEK, KEK_A)
    s = custody.custody_status()
    assert s.volume_present is True
    assert s.kek_present is True
    assert isinstance(s.kek_id, str) and len(s.kek_id) == 12
    assert s.encrypted_key_present is False

    # After a create, encrypted_key_present flips true.
    _store(tmp_path, KEK_A).create(_slot(), private_key=PRIVATE, public_key=PUBLIC)
    s = custody.custody_status()
    assert s.encrypted_key_present is True


def test_status_kek_id_is_not_the_kek(tmp_path):
    store = _store(tmp_path, KEK_A)
    status = store.status()
    # The advertised kek_id is a 12-hex fingerprint, never the KEK bytes/hex.
    assert isinstance(status.kek_id, str) and len(status.kek_id) == 12
    assert KEK_A not in status.kek_id
