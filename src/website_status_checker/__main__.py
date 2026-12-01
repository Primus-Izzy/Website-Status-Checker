"""Allow ``python -m website_status_checker``."""

from .cli.main import cli_entry_point

if __name__ == "__main__":
    cli_entry_point()
