#!/usr/bin/env python3
"""Write Spooler's OpenAPI contract to openapi.json (deterministic).

The app is built with a temporary DATA_DIR so running this from a checkout
never touches real data. The output is sorted and ends with a newline, so CI
can regenerate it (and the frontend types) and fail on any diff.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def build_spec() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="spooler-openapi-") as tmp:
        os.environ["DATA_DIR"] = tmp
        os.environ["SPOOLER_WEB_DIR"] = str(Path(tmp) / "web")
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from httpd import transport
        return transport.create_app().openapi()


def render(spec: dict[str, Any]) -> str:
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stdout", action="store_true", help="Print the JSON instead of writing a file")
    parser.add_argument("--output", type=Path, default=ROOT / "openapi.json",
                        help="Where to write (default: <repo>/openapi.json)")
    args = parser.parse_args()
    text = render(build_spec())
    if args.stdout:
        sys.stdout.write(text)
    else:
        args.output.write_text(text)


if __name__ == "__main__":
    main()
