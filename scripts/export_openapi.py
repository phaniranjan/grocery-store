from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def export_openapi_schema(output_path: Path | None = None) -> str:
    """Export the FastAPI OpenAPI 3.1.0 specification as deterministic JSON."""
    repo_root = Path(__file__).resolve().parents[1]
    backend_dir = repo_root / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    from app.main import app

    spec = app.openapi()
    serialized = json.dumps(spec, indent=2, sort_keys=True) + "\n"

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized, encoding="utf-8", newline="\n")

    return serialized


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export FastAPI OpenAPI 3.1.0 specification cleanly.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path. Writes to stdout when omitted.",
    )
    args = parser.parse_args()
    serialized = export_openapi_schema(args.output)
    if args.output is None:
        sys.stdout.write(serialized)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
