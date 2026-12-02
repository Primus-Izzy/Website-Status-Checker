# Contributing

Thanks for helping improve Website Status Checker. Bug reports, fixes,
documentation and tests are all welcome.

## Set up

```bash
git clone https://github.com/Primus-Izzy/Website-Status-Checker.git
cd Website-Status-Checker
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"              # package, web extra, pytest, ruff, trustme
```

Python 3.9 to 3.13 is supported; please keep code compatible with 3.9 (no
`match`, no `X | Y` type unions at runtime).

## Run the checks

```bash
pytest                               # the whole suite, about 30 seconds
pytest tests/unit                    # fast unit tests only
ruff check src tests examples        # lint (pyflakes plus a few bug-prone patterns)
python -m build && twine check dist/*
```

No test needs internet access. `tests/support/fixture_server.py` starts an
HTTP and HTTPS server on 127.0.0.1 with a route for each situation the
checker must handle, and a resolver that maps test host names (including IDN
names) to it. The SSRF protection refuses loopback addresses, so tests either
construct the checker with `allow_private_networks=True` or use the
`allow_loopback` fixture from `tests/conftest.py`, which patches
`website_status_checker.core.safety.is_public_address` for one test. Do not
weaken the production defaults to make a test pass.

The desktop window tests need Tkinter and a display; they are skipped without
them. On Linux run them with `xvfb-run -a pytest`.

## Making changes

- Add a test that fails without your change, especially for bug fixes.
- Keep the CLI, the web GUI and the desktop GUI on the shared engine in
  `core/`; avoid duplicating checking or output logic in a front end.
- Update the documentation in `README.md` and `docs/` when behaviour changes,
  and add an entry under "Unreleased" in `CHANGELOG.md`.
- The web front end uses no third-party assets: plain CSS in
  `web/static/css/styles.css` and plain JavaScript in `web/static/js/`.
  Insert result data with `textContent`, never `innerHTML`.

Commit messages: a short imperative subject (at most 72 characters) and a body
that explains why.

## Releases

Maintainers bump `__version__` in `src/website_status_checker/__init__.py`,
move the "Unreleased" changelog entries under the new version, and push a tag
`vX.Y.Z`. The release workflow tests, builds, publishes to PyPI with trusted
publishing and pushes the Docker image to GHCR.

## Code of conduct

Be respectful and constructive. Harassment of any kind is not tolerated.
