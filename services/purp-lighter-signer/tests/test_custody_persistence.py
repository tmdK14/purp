"""REAL cross-process durability evidence for envelope custody.

The load-bearing proof that custody survives a process boundary (i.e. a container
restart / redeploy with the same mounted volume + KEK): each step runs in a FRESH
Python interpreter via subprocess with only ``PURP_SIGNER_CUSTODY_DIR`` +
``PURP_SIGNER_MASTER_KEK`` in its environment. A deterministic keypair is passed in
(monkeypatch cannot cross a process boundary), and only the NON-secret fingerprint
is ever printed by a child — the plaintext private key is never emitted.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

import pytest  # noqa: E402

_SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

KEK = "33" * 32  # fixed 32-byte hex KEK; never a real value
WRONG_KEK = "44" * 32
ACCT = "12"
KEY = "0"
# Deterministic keypair passed across the process boundary. The private key must
# never appear in ANY child's stdout/stderr.
PRIVATE = "0xPRIVATE-XPROC-DO-NOT-LEAK-cafebabe0123456789abcdef"
PUBLIC = "0xPUBLIC-XPROC-035de46c44b00000000000000000000000000"

# Child programs. Each re-derives sys.path from SIGNER_ROOT so ``app.custody``
# imports in a bare interpreter, and prints ONLY the sanitized fingerprint.
_CREATE = (
    "import os,sys\n"
    "sys.path.insert(0, os.environ['SIGNER_ROOT'])\n"
    "from app import custody\n"
    "store=custody.build_key_store()\n"
    "slot=custody.Slot(account_index=int(os.environ['ACCT']),api_key_index=int(os.environ['KEY']))\n"
    "m=store.create(slot,private_key=os.environ['TEST_PRIV'],public_key=os.environ['TEST_PUB'])\n"
    "print('FP:'+m.fingerprint)\n"
)

_LOAD_PUBLIC = (
    "import os,sys\n"
    "sys.path.insert(0, os.environ['SIGNER_ROOT'])\n"
    "from app import custody\n"
    "store=custody.build_key_store()\n"
    "slot=custody.Slot(account_index=int(os.environ['ACCT']),api_key_index=int(os.environ['KEY']))\n"
    "m=store.load_public(slot)\n"
    "assert m is not None, 'no record recovered'\n"
    "print('FP:'+m.fingerprint)\n"
)

# Loads the SECRET internally to prove recovery, but prints only a boolean match —
# never the private key itself.
_LOAD_SECRET_MATCHES = (
    "import os,sys\n"
    "sys.path.insert(0, os.environ['SIGNER_ROOT'])\n"
    "from app import custody\n"
    "store=custody.build_key_store()\n"
    "slot=custody.Slot(account_index=int(os.environ['ACCT']),api_key_index=int(os.environ['KEY']))\n"
    "ok=(store.load_secret(slot)==os.environ['TEST_PRIV'])\n"
    "print('SECRET_MATCH:'+str(ok))\n"
)

# Wrong-KEK child: load_secret MUST fail closed -> exit 3.
_WRONG_KEK = (
    "import os,sys\n"
    "sys.path.insert(0, os.environ['SIGNER_ROOT'])\n"
    "from app import custody\n"
    "store=custody.build_key_store()\n"
    "slot=custody.Slot(account_index=int(os.environ['ACCT']),api_key_index=int(os.environ['KEY']))\n"
    "try:\n"
    "    store.load_secret(slot)\n"
    "except custody.CustodyError:\n"
    "    print('FAILCLOSED'); sys.exit(3)\n"
    "print('LEAK'); sys.exit(0)\n"
)


def _run(program, custody_dir, kek=KEK):
    """Run a child program in a FRESH interpreter.

    The parent env is inherited so the interpreter resolves its site-packages
    (cryptography) — on Windows the per-user site is located via ``%APPDATA%``, so
    a hand-built minimal env would drop it. Only the custody inputs are overridden.
    """
    env = dict(os.environ)
    env.update(
        {
            "SIGNER_ROOT": _SERVICE_ROOT,
            "PURP_SIGNER_CUSTODY_DIR": str(custody_dir),
            "PURP_SIGNER_MASTER_KEK": kek,
            "ACCT": ACCT,
            "KEY": KEY,
            "TEST_PRIV": PRIVATE,
            "TEST_PUB": PUBLIC,
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return subprocess.run(
        [sys.executable, "-c", program],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


def _fingerprint(result):
    assert result.returncode == 0, f"child failed: {result.returncode} {result.stderr}"
    line = next(l for l in result.stdout.splitlines() if l.startswith("FP:"))
    return line[len("FP:") :]


def _assert_no_private_leak(result):
    # Neither stream may ever contain the plaintext private key.
    assert PRIVATE not in result.stdout
    assert PRIVATE not in result.stderr


def test_fresh_process_recovers_same_key(tmp_path):
    proc1 = _run(_CREATE, tmp_path)
    _assert_no_private_leak(proc1)
    fp1 = _fingerprint(proc1)

    # A SEPARATE interpreter (different process) recovers the same public key.
    proc2 = _run(_LOAD_PUBLIC, tmp_path)
    _assert_no_private_leak(proc2)
    fp2 = _fingerprint(proc2)

    assert fp1 == fp2
    # Sanity: it really was the expected key.
    import hashlib

    assert fp1 == hashlib.sha256(PUBLIC.encode()).hexdigest()[:16]


def test_third_process_simulates_redeploy_recovery(tmp_path):
    fp1 = _fingerprint(_run(_CREATE, tmp_path))
    # proc2 and proc3 model two independent container restarts on the same volume.
    fp2 = _fingerprint(_run(_LOAD_PUBLIC, tmp_path))
    fp3 = _fingerprint(_run(_LOAD_PUBLIC, tmp_path))
    assert fp1 == fp2 == fp3


def test_fresh_process_recovers_exact_secret(tmp_path):
    _run(_CREATE, tmp_path)
    result = _run(_LOAD_SECRET_MATCHES, tmp_path)
    _assert_no_private_leak(result)  # match is a boolean; the key is never printed
    assert result.returncode == 0, result.stderr
    assert "SECRET_MATCH:True" in result.stdout


def test_wrong_kek_process_cannot_load_secret(tmp_path):
    _run(_CREATE, tmp_path)  # sealed under KEK
    result = _run(_WRONG_KEK, tmp_path, kek=WRONG_KEK)
    _assert_no_private_leak(result)
    # Fail closed: non-zero exit, explicit FAILCLOSED marker, never LEAK.
    assert result.returncode == 3, f"expected fail-closed exit 3, got {result.returncode}: {result.stderr}"
    assert "FAILCLOSED" in result.stdout
    assert "LEAK" not in result.stdout
