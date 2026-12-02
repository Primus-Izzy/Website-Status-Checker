"""Allow ``python -m website_status_checker.desktop``."""

import sys

from .app import main

sys.exit(main())
