"""Allow running the package via ``python -m caching_proxy``."""

from __future__ import annotations

import sys

from caching_proxy.cli import main

if __name__ == "__main__":
    sys.exit(main())
