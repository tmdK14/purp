"""Export the checked-out FastAPI application contract deterministically."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
DEFAULT_OUTPUT = REPO_ROOT / "openapi" / "openapi.json"


def render_openapi() -> bytes:
    sys.path.insert(0, str(API_ROOT))
    from app.main import app

    document = app.openapi()
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail without writing when the checked-in contract differs.",
    )
    args = parser.parse_args()
    output = args.output if args.output.is_absolute() else REPO_ROOT / args.output
    generated = render_openapi()

    if args.check:
        if not output.exists():
            print(f"OpenAPI drift: {output} does not exist", file=sys.stderr)
            return 1
        if output.read_bytes() != generated:
            print(
                f"OpenAPI drift: run {sys.executable} scripts/export_openapi.py",
                file=sys.stderr,
            )
            return 1
        print(f"OpenAPI is current: {output}")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(generated)
    print(f"Wrote {output} ({len(generated)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
