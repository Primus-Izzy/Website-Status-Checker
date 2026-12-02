# FAQ

### A site works in my browser but is reported as `inactive` with 403 or 429.

The server answered, but not with a 2xx status. Many sites behind bot
protection (Cloudflare and similar) answer automated requests with 403, or
with 429 when too many requests arrive. The site is up; it refused the check.
Lower `--concurrent`/`--per-host` and retry later, or treat 403/429 as "up" in
your own analysis of the `status_code` column.

### Why is a URL reported as `blocked_error`?

Its host is a private, loopback or link-local address, a local name such as
`localhost` or `*.internal`, it resolves only to such addresses, or a redirect
pointed to one. This protects the web GUI from being used to reach the network
it runs on. From Python, `WebsiteStatusChecker(allow_private_networks=True)`
checks internal sites on a trusted network; the CLI and the web GUI always
apply the protection.

### Why `invalid_url` for an entry that looks fine?

The `error_message` column says why: an empty cell, a placeholder (`n/a`,
`none`, ...), a scheme other than http/https, a malformed host name, a
reserved top-level domain (`.test`, `.invalid`, `.example`, `.local`) or a
private address. Entries without a scheme are fine; `example.com` becomes
`https://example.com`.

### `ssl_error` for a site that opens in my browser?

Usually an incomplete certificate chain or an expired certificate that the
browser works around (for example with cached intermediate certificates).
`--disable-ssl-verify` skips verification, but then results can be spoofed:
use it only to confirm the diagnosis.

### Some URLs time out although the site is fast.

Check whether many URLs are on the same host: at most `--per-host` (default 10)
requests run against one host at a time. Waiting for that slot does not count
against `--timeout`, but a slow site with many URLs takes a while. Raise
`--per-host` if the site can take it, or raise `--timeout` for slow sites.

### The run was interrupted. Do I have to start again?

No. Run the same command with `--resume`; see
[cli.md](cli.md#interrupting-and-resuming).

### Does it respect robots.txt?

No. The checker makes one `GET` request per URL (plus redirects and retries)
and does not read the response body. It is meant for checking lists of sites,
not crawling them.

### Why does the web GUI lose jobs when it restarts?

Job state is kept in memory to keep the deployment simple (no database). The
uploaded files and results stay on disk until `JOB_RETENTION_HOURS` passes,
but the job IDs that point to them are gone after a restart.

### Can I run the web GUI with several workers?

No: a job started in one worker would be unknown to the others. One process
handles many concurrent jobs because the checks are asynchronous.
