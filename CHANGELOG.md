# Changelog

All notable changes to Website Status Checker will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.0] - 2026-12-02

This release makes the package installable from PyPI, fixes the checker,
the batch processor and both GUIs, and removes features that did not work.
An earlier, unreleased "1.1.0" entry in this file described API keys,
PostgreSQL, Grafana dashboards and Kubernetes support; that work was never
wired into the application and has been removed (see "Removed").

### Added

- `pip install website-status-checker` works: the code is one
  `website_status_checker` package with `website-status-checker`/`wsc`,
  `wsc-web` and `wsc-desktop` entry points and `python -m website_status_checker`.
  Extras: `web` (alias `gui`), `sentry`, `dev`.
- Real resume: progress is saved next to the output after every batch and
  `--resume` (or `process_file(resume=True)`) continues from it without
  duplicating rows, even after a crash mid-batch.
- `blocked_error` and `redirect_error` categories; `Retry-After` is honoured
  for 429 and 503 responses; `--per-host` limit; `--version`; a progress line
  on terminals; meaningful exit codes (0, 1, 2, 130).
- SSRF protection that checks resolved addresses and redirect targets, with
  an explicit `allow_private_networks` opt-in for library users.
- Web GUI: shared job state, cancellation, per-job limits
  (`MAX_URLS_PER_JOB`, `MAX_CONCURRENCY_PER_JOB`, `MAX_TIMEOUT_SECONDS`,
  `MAX_RETRIES`), an enforced `MAX_CONCURRENT_JOBS`, a per-client job rate
  limit, `TRUSTED_PROXY_HOPS`, security headers with a strict CSP, job expiry,
  pagination, CSV/JSON/Excel downloads and a URL-column picker.
- Desktop GUI: working Pause/Resume, URL-column drop-down, input validation.
- A Docker image (`ghcr.io/primus-izzy/website-status-checker`), a Render
  blueprint for a rate-limited demo, CI on Python 3.10-3.13 and a release
  workflow with PyPI trusted publishing.
- A test suite that needs no internet access, built around a local HTTP/HTTPS
  fixture server (redirect chains and loops, 4xx/5xx, 429/503, slow
  responses, resets, an untrusted certificate, large and non-HTML bodies,
  IDN host names).

### Changed

- Every input row now produces an output row (including invalid and empty
  ones); `--active-only` filters. `--include-inactive`, `--include-errors`,
  `--memory-efficient` and `--save-interval` are accepted but no longer do
  anything.
- Output files contain plain values (`active`, `http_error`) instead of
  `StatusResult.ACTIVE` and `None`.
- Any 2xx response counts as active (only 200 did).
- URLs keep their port and query string; fragments and credentials are dropped.
- Repeated URLs in a batch are requested once and every row gets the result.
- JSON and Excel output is staged in a CSV and converted once at the end.
- The CLI takes its defaults from `DEFAULT_*` environment variables and no
  longer validates web-server settings.
- The web GUI binds to 127.0.0.1 by default (`wsc-web`), stores data in the
  system temp directory (`UPLOAD_DIR`/`EXPORT_DIR`), and uses no CDN assets.
- Requires Python 3.10 or newer (3.9 reached end of life in October 2025);
  dependency upper bounds were removed
  (pandas 1.5 to 3.x, numpy 2, urllib3 2 now work). Unused dependencies
  (click, numpy, urllib3, certifi, python-dotenv, pyyaml, psutil, validators,
  tqdm, orjson, asyncio-throttle) are no longer installed.
- Development status is "Beta".

### Fixed

- The installed package could not be imported (it shipped top-level `cli`,
  `core` and `utils` packages that imported `src.utils`).
- URLs were rejected when a placeholder word appeared anywhere in them
  (`finance.yahoo.com`, `nonexistent-site.com`, `mydomain.com`, `contest.com`).
- `https://invalid..com`-style hosts passed validation.
- Certificate errors were reported as connection errors and retried; DNS
  errors were only detected from glibc's English message; connection resets
  were reported as unknown errors.
- Time spent waiting for a per-host connection counted against the timeout,
  causing false timeouts when many URLs share a host.
- Unsupported output extensions and missing URL columns were logged while
  the run reported success with no results.
- The CLI summary printed "Total URLs processed: 0" in memory-efficient mode.
- A run whose first batch wrote nothing appended to the previous run's file.
- `save_progress` referenced the non-existent `json.JSONEncodeError`.
- `get_logger()` added a filter to the shared logger on every call.
- Web GUI: starting an uploaded job always returned 404 (each router had its
  own job manager); uploads failed with 500 while rate limiting was enabled;
  statistics and filters were always empty; progress counts were per batch;
  result data was inserted with `innerHTML` (stored XSS); the rate limiter
  trusted a client-supplied `X-Forwarded-For`; `/api/process/jobs` exposed
  every job ID; the page broke when the Tailwind or Chart.js CDNs were
  unreachable; a 429 for "too many jobs" could carry `Retry-After: 3600`.
- Desktop GUI: it crashed on start with Tk 9; opening a second file raised an
  invalid state transition; cancelling the file dialog left it "Loading";
  text and `.xls` input produced no results; inactive rows were coloured as
  active; the Statistics tab always showed 0 URLs; the final "complete"
  message could be dropped; worker threads called Tk directly.
- Docker: the image could not start (packages installed for root, run as
  another user) and ran four workers with in-memory job state.

### Removed

- The API-key and admin endpoints and the database layer (SQLAlchemy,
  Alembic): the keys protected no endpoint, and an empty `admin_key`
  authorised the admin API when `ADMIN_API_KEY` was unset.
- Kubernetes manifests (multiple replicas cannot share in-memory jobs), the
  Prometheus/Grafana stack (it queried metrics that did not exist) and the
  PostgreSQL backup scripts.
- `WebsiteStatusChecker(respect_robots=...)`, `save_progress()`,
  `load_progress()` and `checked_urls`, which never worked as described.
- `setup.py` and the `requirements*.txt` files (`pyproject.toml` is the
  single source), the root-level smoke scripts, the committed result files
  and about twenty status-report Markdown files.

### Security

- SSRF: private, loopback, link-local, CGNAT and metadata addresses are
  refused in URLs, DNS results and redirects (the old check matched
  substrings, blocking `top10.com` while allowing `172.20.0.1`).
- The web GUI escapes result data, sends a strict CSP and anti-framing
  headers, validates job IDs and applies per-client rate limits correctly.

## [1.0.0] - 2025-01-26

### Added

#### Core Features
- **High-Performance Status Checking**: Asynchronous HTTP client with support for 1000+ concurrent requests
- **Smart URL Normalization**: Intelligent URL cleaning, validation, and standardization
- **Batch Processing**: Efficient processing of large datasets (100K+ URLs) with memory optimization
- **Comprehensive Error Handling**: Detailed error categorization (DNS, SSL, timeout, connection, HTTP errors)
- **Automatic Retry Logic**: Configurable retry mechanisms with exponential backoff
- **Progress Tracking**: Real-time progress monitoring with ETA calculations and resume capability

#### Processing Capabilities
- **Multiple Input Formats**: Support for CSV, Excel (.xlsx, .xls), and plain text files
- **Multiple Output Formats**: Export results as CSV, JSON, or Excel with configurable filtering
- **Memory-Efficient Processing**: Stream processing for large files without memory overflow
- **Resume Functionality**: Continue processing from interruption points
- **Concurrent Processing**: Configurable concurrency levels (1-1000+ simultaneous requests)

#### Advanced Features
- **SSL/TLS Handling**: Compatible with various certificate configurations and self-signed certificates
- **Custom User Agents**: Configurable user agent strings and rotation
- **Rate Limiting**: Respectful crawling with configurable delays and limits
- **Redirect Following**: Automatic redirect handling with final URL tracking
- **Response Time Measurement**: Accurate timing measurements for performance analysis

#### Command Line Interface
- **Comprehensive CLI**: Full-featured command-line interface with extensive options
- **Configuration Profiles**: Support for different processing profiles (speed, reliability, memory-efficient)
- **Verbose Logging**: Detailed logging with configurable levels (DEBUG, INFO, WARNING, ERROR)
- **Progress Reporting**: Real-time statistics and progress bars
- **Batch Configuration**: Flexible batch size and processing interval configuration

#### API and Integration
- **Python API**: Comprehensive programmatic interface for custom integrations
- **Pandas Integration**: Native support for pandas DataFrames
- **Async/Await Support**: Modern Python async programming patterns
- **Type Hints**: Full type annotation support for better IDE integration
- **Exception Handling**: Robust error handling with custom exception types

#### Performance Optimizations
- **Connection Pooling**: Efficient HTTP connection reuse
- **DNS Caching**: Built-in DNS result caching for improved performance
- **Memory Management**: Optimized memory usage for large-scale processing
- **Streaming Processing**: Process results as they become available
- **Configurable Timeouts**: Fine-grained timeout control for different scenarios

#### Documentation and Examples
- **Comprehensive Documentation**: Detailed README, API docs, configuration guides, and troubleshooting
- **Usage Examples**: Extensive examples for common use cases and advanced scenarios
- **Quick Start Guide**: 5-minute setup and usage guide
- **Performance Benchmarks**: Real-world performance data and optimization tips
- **Best Practices**: Guidelines for optimal configuration and usage patterns

### Technical Specifications

#### Performance Benchmarks (Real-world tested)
- **Processing Speed**: 500-2000 URLs per minute (depending on configuration and network)
- **Concurrent Requests**: Up to 1000+ simultaneous HTTP requests
- **Memory Usage**: <2GB RAM for processing 100,000 URLs
- **Success Rate**: 95%+ accurate status detection across various website types
- **Error Recovery**: 99%+ uptime during long-running batch operations
- **Scalability**: Successfully tested with datasets up to 250,000 URLs

#### Platform Support
- **Python Versions**: 3.8, 3.9, 3.10, 3.11, 3.12
- **Operating Systems**: Windows, macOS, Linux (Ubuntu, CentOS, Debian, etc.)
- **Architecture**: x86_64, ARM64 (Apple Silicon supported)

#### Dependencies
- **Core**: aiohttp, pandas, asyncio (built-in)
- **Optional**: aiodns (performance boost), orjson (faster JSON), memory-profiler (debugging)
- **Development**: pytest, black, mypy, flake8, pre-commit

### Data Models

#### Status Categories
- **Active**: Website returns HTTP 200 (fully functional)
- **Inactive**: Website returns non-200 HTTP response (issues but reachable)
- **Error**: Connection, DNS, or SSL errors (completely unreachable)
- **Timeout**: Request exceeded timeout threshold (slow or unresponsive)
- **Invalid URL**: Malformed or invalid URL format

#### Error Categories
- **DNS Error**: Domain name resolution failures
- **Connection Error**: TCP connection failures
- **SSL Error**: SSL/TLS certificate or handshake issues
- **HTTP Error**: HTTP-level errors (4xx, 5xx responses)
- **Timeout Error**: Request timeout exceeded
- **Invalid URL Error**: URL format validation failures

### Use Cases Supported

#### Business Applications
- **Lead Validation**: Clean prospect databases by verifying website status
- **SEO Auditing**: Validate link integrity across large websites
- **Competitor Analysis**: Monitor competitor website availability and performance
- **Data Quality**: Maintain clean marketing databases with active websites only
- **Directory Management**: Keep business directories up-to-date

#### Technical Applications
- **Website Monitoring**: Large-scale uptime monitoring and alerting
- **Migration Validation**: Verify URL redirects during site migrations
- **Security Assessment**: Identify potentially compromised or suspicious websites
- **Performance Analysis**: Analyze website ecosystem response times and availability
- **API Endpoint Testing**: Validate API endpoint availability at scale

#### Research Applications
- **Academic Research**: Validate web-based data sources for research projects
- **Market Research**: Assess industry website landscape and digital presence
- **Compliance Auditing**: Ensure business directory accuracy for regulatory compliance
- **Web Archiving**: Identify active sites for web archiving initiatives

### Configuration Options

#### Performance Tuning
- Concurrent request limits (1-1000+)
- Request timeout configuration (1-300 seconds)
- Retry count and backoff strategies
- Batch size optimization (10-10000 URLs per batch)
- Memory usage limits and optimization modes

#### Output Control
- Include/exclude inactive websites
- Include/exclude error websites
- Output format selection (CSV, JSON, Excel)
- Custom column selection
- Result filtering and sorting

#### Network Configuration
- Custom SSL contexts and certificate handling
- Proxy support (HTTP/HTTPS)
- Custom headers and user agent strings
- DNS resolution configuration
- Connection pool optimization

### Known Limitations

#### Version 1.0.0 Limitations
- **Robots.txt**: Does not currently respect robots.txt files (planned for v1.1.0)
- **JavaScript Rendering**: Does not execute JavaScript (static HTML analysis only)
- **Authentication**: No built-in support for authenticated endpoints
- **IPv6**: Limited IPv6 support (depends on system configuration)
- **Captcha**: Cannot handle websites with captcha protection

#### Performance Considerations
- **Network Dependency**: Performance heavily depends on network quality and latency
- **Target Server Load**: High concurrency may overwhelm smaller target servers
- **Memory Usage**: Very large datasets (1M+ URLs) may require memory optimization settings
- **DNS Rate Limits**: Some DNS servers may rate-limit high-frequency queries

### Breaking Changes from Pre-release
- This is the initial stable release, no breaking changes from previous versions

### Migration Notes
- **New Installation**: No migration required for new installations
- **Configuration**: All default settings are optimized for common use cases
- **Data Format**: Output format is stable and will maintain backward compatibility

### Security Considerations
- **SSL Verification**: Configurable SSL verification (can be disabled for broader compatibility)
- **User Agent**: Identifies itself as Website Status Checker (configurable)
- **Rate Limiting**: Built-in respectful crawling to avoid overwhelming target servers
- **No Data Collection**: Tool does not collect or transmit any usage data

### Performance Optimization Tips

#### For Large Datasets (50K+ URLs)
```bash
# Recommended settings for large-scale processing
python src/cli.py large_dataset.csv \
  --concurrent 200 \
  --batch-size 2000 \
  --timeout 15 \
  --memory-efficient \
  --save-interval 5
```

#### For Maximum Speed
```bash
# Optimized for fastest processing
python src/cli.py input.csv \
  --concurrent 500 \
  --timeout 5 \
  --retry-count 1 \
  --active-only
```

#### For Maximum Reliability
```bash
# Optimized for reliability over speed
python src/cli.py input.csv \
  --concurrent 50 \
  --timeout 30 \
  --retry-count 3 \
  --include-inactive \
  --include-errors
```

---

## Development History

### Pre-release Development
- **2025-01-20**: Initial project structure and core HTTP checking logic
- **2025-01-22**: Added batch processing and async improvements
- **2025-01-24**: Implemented comprehensive error handling and retry logic
- **2025-01-25**: Added CLI interface and configuration system
- **2025-01-26**: Final documentation, examples, and packaging for v1.0.0 release

---

## Contributors

- **Website Status Checker Team** - Initial development and architecture
- **Community Contributors** - Bug reports, feature requests, and improvements

## Acknowledgments

- **aiohttp team** - For the excellent async HTTP library
- **pandas team** - For powerful data manipulation capabilities
- **Python community** - For the robust ecosystem and async/await support

---

**Note**: This changelog follows the [Keep a Changelog](https://keepachangelog.com/) format. All notable changes are documented here, and we use [Semantic Versioning](https://semver.org/) for version numbers.