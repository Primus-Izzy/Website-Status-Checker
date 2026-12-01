"""Command-line launcher for the web GUI (``wsc-web``)."""

import argparse
import sys
from typing import List, Optional


def main(argv: Optional[List[str]] = None) -> int:
    try:
        import uvicorn
    except ImportError:  # pragma: no cover - depends on the installed extras
        print(
            "The web GUI needs extra dependencies. Install them with:\n"
            "    pip install 'website-status-checker[web]'",
            file=sys.stderr,
        )
        return 1

    from .config import get_settings

    settings = get_settings()
    parser = argparse.ArgumentParser(
        prog="wsc-web",
        description="Run the Website Status Checker web GUI.",
    )
    parser.add_argument("--host", default=settings.host, help=f"Bind address (default: {settings.host})")
    parser.add_argument("--port", type=int, default=settings.port, help=f"Port (default: {settings.port})")
    args = parser.parse_args(argv)

    # Job state is kept in memory, so the app must run in a single process.
    uvicorn.run(
        "website_status_checker.web.main:app",
        host=args.host,
        port=args.port,
        workers=1,
        log_level=settings.log_level.lower(),
        proxy_headers=False,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
