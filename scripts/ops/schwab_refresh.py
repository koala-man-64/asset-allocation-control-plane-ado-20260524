"""CLI entrypoint for the scheduled Schwab token refresh job."""

from __future__ import annotations

import logging
import sys

from schwab.refresh import RefreshDaemon


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return RefreshDaemon().run_once()


if __name__ == "__main__":
    sys.exit(main())
