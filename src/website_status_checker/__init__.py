"""
Website Status Checker

Check the HTTP status of many websites concurrently, from a CSV, Excel or
text file, with a command-line interface, a FastAPI web GUI and a Tkinter
desktop GUI.

Command line::

    website-status-checker websites.csv --output results.csv
    python -m website_status_checker websites.csv --output results.csv

Library::

    import asyncio
    from website_status_checker import WebsiteStatusChecker

    async def main():
        checker = WebsiteStatusChecker(timeout=10)
        try:
            result = await checker.check_website("https://www.python.org")
            print(result.status_result.value, result.status_code)
        finally:
            await checker.close()

    asyncio.run(main())
"""

__version__ = "1.1.0"
__author__ = "Isreal Oyarinde"
__license__ = "MIT"

from .core.batch import BatchConfig, BatchProcessor, ProcessingStats
from .core.checker import (
    CheckerStats,
    CheckResult,
    ErrorCategory,
    StatusResult,
    WebsiteStatusChecker,
)

__all__ = [
    "WebsiteStatusChecker",
    "BatchProcessor",
    "BatchConfig",
    "CheckResult",
    "CheckerStats",
    "ProcessingStats",
    "StatusResult",
    "ErrorCategory",
    "__version__",
]
