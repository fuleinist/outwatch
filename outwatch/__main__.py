"""Entry point for `python -m outwatch`."""

from __future__ import annotations

import sys

from outwatch.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
