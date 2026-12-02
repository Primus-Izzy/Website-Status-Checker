"""
Using website_status_checker as a library.

    pip install website-status-checker
    python examples/library_usage.py

The script checks two URLs, then processes examples/sample_websites.csv and
writes sample_results.csv in the current directory.
"""

import asyncio
from pathlib import Path
from typing import List

from website_status_checker import BatchConfig, BatchProcessor, WebsiteStatusChecker

HERE = Path(__file__).resolve().parent


async def check_urls(urls: List[str]) -> None:
    """Check a few URLs and print one line per result."""
    async with WebsiteStatusChecker(timeout=10, retry_count=1) as checker:
        for result in await checker.check_websites_batch(urls):
            detail = result.error_message or result.final_url
            print(f"{result.status_result.value:12} {result.status_code:>3}  {result.url}  {detail}")


async def check_file(input_file: Path, output_file: Path, **config) -> None:
    """Check every row of a CSV/Excel/text file and write the results."""

    def show_progress(stats, results):
        print(f"  {stats.processed}/{stats.total_input_urls} checked, {stats.active_websites} active")

    processor = BatchProcessor(BatchConfig(**config), progress_callback=show_progress)
    stats = await processor.process_file(input_file, output_file, url_column="url")
    print(
        f"Done: {stats.active_websites} active, {stats.inactive_websites} inactive, "
        f"{stats.error_websites} errors/timeouts/invalid. Results in {output_file}"
    )


async def main() -> None:
    await check_urls(["https://www.python.org", "https://httpbin.org/status/404"])
    await check_file(
        HERE / "sample_websites.csv",
        Path("sample_results.csv"),
        batch_size=10,
        max_concurrent=20,
        timeout=10,
        retry_count=1,
    )


if __name__ == "__main__":
    asyncio.run(main())
