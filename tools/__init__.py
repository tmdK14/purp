"""Repo-root ``tools`` package (internal CLIs such as ``tools.purp_admin``).

This ``__init__.py`` intentionally makes ``tools`` a *regular* package rather
than an implicit namespace package. A dependency installed into ``site-packages``
also ships a top-level ``tools`` package; without this file, that regular
site-packages package shadows the repo-root namespace ``tools`` (Python resolves
a regular package ahead of a namespace portion found earlier on ``sys.path``),
which broke ``import tools.purp_admin`` when the backend test suite ran from
``apps/api``. Marking the repo root's ``tools`` as a regular package makes it win
at its earlier ``sys.path`` position.
"""
