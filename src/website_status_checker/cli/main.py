"""
Command-line interface: ``website-status-checker`` / ``wsc``.

Reads URLs from a CSV, Excel or text file, checks them concurrently and
writes one result row per input row to a CSV, JSON or Excel file.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path
from typing import List, Optional

from website_status_checker import __version__

from ..config import BatchConfig as BatchDefaults
from ..config import CheckerConfig
from ..core.batch import (
    SUPPORTED_INPUT_FORMATS,
    SUPPORTED_OUTPUT_FORMATS,
    BatchConfig,
    BatchProcessor,
    InputFileError,
    ProcessingStats,
    progress_path_for,
)
from ..utils.logging_config import get_logger
from ..utils.logging_config import setup_logging as setup_structured_logging

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130


def setup_logging(verbose: bool = False, debug: bool = False, log_file: Optional[str] = None,
                  json_format: bool = False) -> None:
    """Configure logging: WARNING by default, INFO with --verbose, DEBUG with --debug."""
    level = "DEBUG" if debug else "INFO" if verbose else "WARNING"
    setup_structured_logging(
        log_level=level,
        log_format="json" if json_format else "text",
        log_file=log_file,
        enable_console=True,
    )


def create_argument_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    # Defaults can be set with DEFAULT_CONCURRENT, DEFAULT_TIMEOUT, DEFAULT_RETRY_COUNT,
    # DEFAULT_BATCH_SIZE and SSL_VERIFY_DEFAULT (see .env.example).
    checker_defaults = CheckerConfig()
    batch_defaults = BatchDefaults()
    parser = argparse.ArgumentParser(
        prog="website-status-checker",
        description="Check whether the websites listed in a CSV, Excel or text file are up.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Every input row produces one output row. status_result is one of:
  active (2xx), inactive (other HTTP status), error, timeout, invalid_url

Examples:
  website-status-checker websites.csv -o results.csv
  wsc companies.xlsx -o results.xlsx --url-column "Website URL"
  wsc urls.txt -o results.json --concurrent 200 --timeout 15
  wsc websites.csv -o active.csv --active-only
  wsc websites.csv -o results.csv --resume     # continue an interrupted run
""",
    )
    parser.add_argument("input_file", help="Input file (.csv, .xlsx, .xls or .txt with one URL per line)")
    parser.add_argument("--output", "-o", default="website_status_results.csv",
                        help="Output file: .csv, .json or .xlsx (default: website_status_results.csv)")
    parser.add_argument("--url-column", default="url",
                        help="Column holding the URLs; matched case-insensitively (default: url)")
    parser.add_argument("--report", help="Also write a JSON summary report to this file")

    tuning = parser.add_argument_group("performance")
    tuning.add_argument("--batch-size", type=int, default=batch_defaults.batch_size,
                        help=f"URLs per batch; progress is saved after each batch (default: {batch_defaults.batch_size})")
    tuning.add_argument("--concurrent", type=int, default=checker_defaults.max_concurrent,
                        help=f"Maximum simultaneous requests (default: {checker_defaults.max_concurrent})")
    tuning.add_argument("--per-host", type=int, default=10,
                        help="Maximum simultaneous requests to one host (default: 10)")
    tuning.add_argument("--timeout", type=float, default=checker_defaults.timeout,
                        help=f"Seconds per attempt, including redirects (default: {checker_defaults.timeout})")
    tuning.add_argument("--retry-count", type=int, default=checker_defaults.retry_count,
                        help=f"Retries after timeouts, connection errors and 429/503 (default: {checker_defaults.retry_count})")

    output = parser.add_argument_group("output")
    output.add_argument("--active-only", action="store_true", help="Only write rows whose status is active")
    output.add_argument("--format", choices=["csv", "json", "xlsx"],
                        help="Output format when the output file has no extension")
    output.add_argument("--resume", action="store_true",
                        help="Continue an interrupted run from <output>.progress.json")

    logs = parser.add_argument_group("logging")
    logs.add_argument("--verbose", "-v", action="store_true", help="Log progress and settings")
    logs.add_argument("--debug", action="store_true", help="Log debugging details")
    logs.add_argument("--log-file", help="Also write logs to this file")
    logs.add_argument("--json-logs", action="store_true", help="Write logs as JSON lines")
    logs.add_argument("--quiet", "-q", action="store_true", help="Print nothing except errors")

    security = parser.add_argument_group("security")
    security.add_argument("--disable-ssl-verify", action="store_true",
                          default=not checker_defaults.verify_ssl,
                          help="Do not verify TLS certificates (insecure; for testing only)")

    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    # Accepted for backward compatibility with 1.0; they no longer change anything.
    for flag in ("--include-inactive", "--include-errors", "--memory-efficient"):
        parser.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--save-interval", type=int, help=argparse.SUPPRESS)
    return parser


def validate_arguments(args: argparse.Namespace) -> None:
    """Check arguments and resolve the output format. Raises ValueError/FileNotFoundError."""
    input_path = Path(args.input_file)
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {args.input_file}")
    if input_path.suffix.lower() not in SUPPORTED_INPUT_FORMATS:
        raise ValueError(
            f"Unsupported input format '{input_path.suffix}'. Supported: {', '.join(SUPPORTED_INPUT_FORMATS)}"
        )
    if args.batch_size < 1:
        raise ValueError("Batch size must be at least 1")
    if args.concurrent < 1:
        raise ValueError("Concurrent requests must be at least 1")
    if args.per_host < 1:
        raise ValueError("--per-host must be at least 1")
    if args.timeout <= 0:
        raise ValueError("Timeout must be greater than 0")
    if args.retry_count < 0:
        raise ValueError("Retry count cannot be negative")

    output_path = Path(args.output)
    suffix = output_path.suffix.lower()
    if not suffix:
        output_path = output_path.with_suffix("." + (args.format or "csv"))
    elif suffix not in SUPPORTED_OUTPUT_FORMATS:
        raise ValueError(
            f"Unsupported output format '{suffix}'. Use one of: {', '.join(SUPPORTED_OUTPUT_FORMATS)}"
        )
    elif args.format and "." + args.format != suffix:
        print(f"Warning: --format {args.format} ignored; writing {suffix[1:]} because of the file extension",
              file=sys.stderr)
    args.output = str(output_path)
    args.format = output_path.suffix[1:]
    if output_path.resolve() == input_path.resolve():
        raise ValueError("The output file must be different from the input file")


def print_banner() -> None:
    print(f"Website Status Checker {__version__}")


class _ProgressLine:
    """Single-line progress display on stderr (only when it is a terminal)."""

    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.shown = False

    def __call__(self, stats: ProcessingStats, results: list) -> None:
        if not self.enabled:
            return
        total = f"/{stats.total_input_urls:,}" if stats.total_input_urls else ""
        line = (
            f"\rChecked {stats.processed:,}{total} ({stats.completion_percentage:.1f}%) | "
            f"active {stats.active_websites:,} | {stats.processing_rate:.1f} URLs/s | "
            f"ETA {stats.estimated_completion or '--'}   "
        )
        sys.stderr.write(line)
        sys.stderr.flush()
        self.shown = True

    def finish(self) -> None:
        if self.shown:
            sys.stderr.write("\n")
            sys.stderr.flush()


async def main(argv: Optional[List[str]] = None) -> int:
    """Run the CLI and return an exit code."""
    try:
        parser = create_argument_parser()
    except ValueError as exc:
        print(f"Error: invalid default in environment variables: {exc}", file=sys.stderr)
        return EXIT_USAGE
    args = parser.parse_args(argv)

    try:
        validate_arguments(args)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if not args.quiet:
        setup_logging(verbose=args.verbose, debug=args.debug, log_file=args.log_file, json_format=args.json_logs)
        if not args.json_logs:
            print_banner()
    else:
        setup_logging(log_file=args.log_file, json_format=args.json_logs)
    logger = get_logger(__name__)

    if args.disable_ssl_verify:
        logger.warning("SSL certificate verification is disabled; results can be spoofed.")

    config = BatchConfig(
        batch_size=args.batch_size,
        max_concurrent=args.concurrent,
        limit_per_host=args.per_host,
        timeout=args.timeout,
        retry_count=args.retry_count,
        resume_on_failure=args.resume,
        output_format=args.format,
        include_inactive=not args.active_only,
        include_errors=not args.active_only,
        verify_ssl=not args.disable_ssl_verify,
    )
    logger.info(
        f"Input: {args.input_file} | Output: {args.output} | column: {args.url_column} | "
        f"batch size {config.batch_size} | concurrency {config.max_concurrent} (per host {config.limit_per_host}) | "
        f"timeout {config.timeout:g}s | retries {config.retry_count} | verify TLS {config.verify_ssl}"
    )

    progress = _ProgressLine(enabled=not args.quiet and sys.stderr.isatty())
    processor = BatchProcessor(config, progress_callback=progress)
    output_path = Path(args.output)
    started = time.time()
    try:
        stats = await processor.process_file(
            input_file=Path(args.input_file),
            output_file=output_path,
            url_column=args.url_column,
            resume=args.resume,
        )
    except (asyncio.CancelledError, KeyboardInterrupt):
        progress.finish()
        _print_interrupted(output_path)
        return EXIT_INTERRUPTED
    except (FileNotFoundError, InputFileError, ValueError) as exc:
        progress.finish()
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        progress.finish()
        print(f"Error: {exc}", file=sys.stderr)
        if progress_path_for(output_path).exists():
            print("Progress was saved. Re-run with --resume to continue.", file=sys.stderr)
        return EXIT_ERROR
    progress.finish()

    if not args.quiet:
        elapsed = time.time() - started
        resumed = f" ({stats.resumed_rows:,} from the previous run)" if stats.resumed_rows else ""
        print(f"Rows checked:      {stats.processed:,}{resumed}")
        print(f"Active:            {stats.active_websites:,} ({stats.success_rate:.1f}%)")
        print(f"Inactive:          {stats.inactive_websites:,}")
        print(f"Error/timeout/invalid: {stats.error_websites:,}")
        print(f"Time:              {elapsed:.1f}s ({stats.processing_rate:.1f} URLs/s)")
        print(f"Results:           {output_path}")

    if args.report:
        processor.generate_report(Path(args.report))
        if not args.quiet:
            print(f"Report:            {args.report}")
    return EXIT_OK


def _print_interrupted(output_path: Path) -> None:
    print("\nInterrupted.", file=sys.stderr)
    if progress_path_for(output_path).exists():
        print("Progress was saved. Re-run the same command with --resume to continue.", file=sys.stderr)


def cli_entry_point() -> None:
    """Console-script entry point."""
    try:
        exit_code = asyncio.run(main())
    except KeyboardInterrupt:
        print("\nInterrupted. Re-run the same command with --resume to continue.", file=sys.stderr)
        exit_code = EXIT_INTERRUPTED
    sys.exit(exit_code)


if __name__ == "__main__":  # pragma: no cover
    cli_entry_point()
