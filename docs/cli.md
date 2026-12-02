# Command-line tool

`website-status-checker` (short alias `wsc`, or `python -m website_status_checker`)
checks every row of an input file and writes one result row per input row.

```bash
website-status-checker INPUT_FILE [-o OUTPUT] [options]
```

## Input

| format | how URLs are read |
|---|---|
| `.csv` | the `url` column (or `--url-column NAME`, matched case-insensitively). UTF-8 with or without a BOM; undecodable bytes are replaced. |
| `.xlsx`, `.xls` | the same column of the first sheet. Blank rows at the end of a sheet are ignored. |
| `.txt` | one URL per line; blank lines are skipped. |

Values are normalised before they are requested: surrounding spaces are
removed, `https://` is added when the scheme is missing, the scheme and host
are lower-cased, and fragments and `user:password@` parts are dropped. The
port, path and query string are kept. A cell that is empty, a placeholder
(`n/a`, `null`, `none`, `tbd`, ...), not an http(s) URL (`mailto:`, `ftp:`,
...), a malformed host name, a reserved domain (`.test`, `.invalid`,
`.example`, `.local`, `.localhost`) or a private address is reported as
`invalid_url` with the reason; it is not requested.

## Output

The extension of `-o/--output` selects the format (default
`website_status_results.csv`):

- `.csv`: rows are appended after every batch.
- `.json`: a JSON array of objects.
- `.xlsx`: an Excel sheet.

JSON and Excel output is staged in `OUTPUT.partial.csv` and converted when the
run completes. An output path without an extension gets `--format`
(`csv` by default); any other extension is refused.

The columns are described in the [README](../README.md#what-the-results-mean).
By default every input row is written; `--active-only` keeps only active sites.

## Options

| option | default | meaning |
|---|---|---|
| `-o, --output FILE` | `website_status_results.csv` | results file (`.csv`, `.json`, `.xlsx`) |
| `--url-column NAME` | `url` | column holding the URLs |
| `--report FILE` | | also write a JSON summary of the run |
| `--batch-size N` | 1000 | rows per batch; progress is saved after each batch |
| `--concurrent N` | 100 | requests in flight at once |
| `--per-host N` | 10 | requests in flight to one host (`host:port`) |
| `--timeout SECONDS` | 10 | time allowed per attempt, including redirects |
| `--retry-count N` | 2 | retries after timeouts, connection errors and 429/503 responses |
| `--active-only` | | write only rows whose status is `active` |
| `--format csv\|json\|xlsx` | | format for an output path without extension |
| `--resume` | | continue an interrupted run (see below) |
| `--disable-ssl-verify` | | do not verify TLS certificates (insecure) |
| `-v, --verbose` / `--debug` | | log settings and progress / debugging details |
| `--log-file FILE` / `--json-logs` | | also log to a file / log JSON lines |
| `-q, --quiet` | | print nothing but errors |
| `--version` | | print the version |

The defaults of `--concurrent`, `--timeout`, `--retry-count`, `--batch-size` and
TLS verification can be set with the environment variables `DEFAULT_CONCURRENT`,
`DEFAULT_TIMEOUT`, `DEFAULT_RETRY_COUNT`, `DEFAULT_BATCH_SIZE` and
`SSL_VERIFY_DEFAULT`. The 1.0 options `--include-inactive`, `--include-errors`,
`--memory-efficient` and `--save-interval` are still accepted but no longer do
anything (every row is written, input is always streamed, progress is saved
after every batch).

On an interactive terminal a progress line shows rows checked, active sites,
the rate and the estimated time left.

## Exit codes

| code | meaning |
|---|---|
| 0 | finished |
| 1 | the input could not be read (e.g. the URL column is missing) or the output could not be written |
| 2 | invalid arguments: missing input file, unsupported format, invalid option value |
| 130 | interrupted (Ctrl-C); progress was saved |

## Interrupting and resuming

After each batch the results are flushed to disk and the progress is written
to `OUTPUT.progress.json`. If a run is interrupted (Ctrl-C, a crash, a killed
process), run the same command again with `--resume`:

```bash
wsc websites.csv -o results.csv --batch-size 500
^C
Interrupted.
Progress was saved. Re-run the same command with --resume to continue.
wsc websites.csv -o results.csv --batch-size 500 --resume
```

The rows already written are kept and only the remaining rows are checked.
Rows written after the last checkpoint (if the process died mid-batch) are
removed first, so no row appears twice. Resuming requires the same input file
(unchanged size and modification time) and the same URL column; otherwise the
run starts over. A run without `--resume` always starts over and replaces the
output file.

## Performance

- `--concurrent` bounds the total number of requests in flight;
  `--per-host` keeps you from hammering a single server and also bounds how
  fast a list of URLs on one site can be checked.
- `--batch-size` also bounds concurrency (a batch must finish before the next
  starts) and sets how much work a resume may repeat.
- Waiting for a free per-host slot does not count against `--timeout`.
- Memory is dominated by the interpreter and pandas (about 110 MB); input is
  streamed and results are written batch by batch, so a 50,000-row CSV needs
  no more than a 50-row one. Excel input is read into memory in one go.
- Measured locally against a fixture server that answers in 50 ms: 2,000 URLs
  took 11 s at `--concurrent 10`, 2.6 s at 50 and 1.3 s at 200.

## Exit summary

```
Website Status Checker 1.1.0
Rows checked:      50,000
Active:            42,500 (85.0%)
Inactive:          5,500
Error/timeout/invalid: 2,000
Time:              9.2s (5435.2 URLs/s)
Results:           results.csv
```
