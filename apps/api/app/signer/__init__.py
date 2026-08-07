"""Signer boundary for live execution (Plan 2).

Plan 2 defines the *ports* and the *canonical payloads* only. There is no
production signing implementation: the default ``SignerPort`` and
``ReadAuthPort`` fail closed, so no order can be signed or submitted and no
authenticated read can be performed in production until Plan 3 installs the
isolated signer. Raw private keys, ``os.getenv`` key lookups, mnemonics, and
direct ``lighter.SignerClient`` construction are prohibited in this package
and everywhere in ``app/`` runtime code.
"""
