#!/usr/bin/env python3
"""Legacy entry point. Prefer `wt download <titleId>`.

Kept so old commands keep working:
    python naver_dl.py 183559 --eps 1-3 --out out
"""
import sys

try:
    from toonbi.cli import main
except ModuleNotFoundError as exc:  # rich/pillow not installed for this interpreter
    print(
        f"missing dependency ({exc.name}).\n"
        "install once with:\n"
        "  python3 -m venv .venv && .venv/bin/pip install -e .\n"
        "then run:\n"
        "  .venv/bin/python naver_dl.py <titleId> --eps 1-3\n"
        "  .venv/bin/wt download <titleId> --eps 1-3",
        file=sys.stderr,
    )
    raise SystemExit(2) from None

if __name__ == "__main__":
    print("note: naver_dl.py is deprecated, use `wt download`", file=sys.stderr)
    raise SystemExit(main(["download", *sys.argv[1:]]))
