"""Display logic for result rows (no Tkinter needed, so it can be unit-tested)."""

from typing import Dict

from website_status_checker.desktop.utils.formatters import format_response_time

STATUS_FILTERS = {
    "All": None,
    "Active": {"active"},
    "Inactive": {"inactive"},
    "Error": {"error", "timeout", "invalid_url"},
}


def _text(value) -> str:
    """Cell value as text (pandas gives NaN for empty cells)."""
    if value is None or (isinstance(value, float) and value != value):
        return ""
    return str(value)


def result_status(result: Dict) -> str:
    """Status of a result row (results files use 'status_result')."""
    return _text(result.get("status_result", result.get("status", ""))).lower()


def status_tag(status: str) -> str:
    """Row colour tag. Exact match: the old substring test coloured 'inactive' rows as active."""
    status = status.lower()
    if status == "active":
        return "active"
    if status == "inactive":
        return "inactive"
    return "error"


def matches_filter(result: Dict, status_filter: str, text: str) -> bool:
    allowed = STATUS_FILTERS.get(status_filter)
    if allowed is not None and result_status(result) not in allowed:
        return False
    if text:
        haystack = " ".join(
            _text(result.get(key, "")) for key in ("url", "error_message", "error", "final_url")
        ).lower()
        if text.lower() not in haystack:
            return False
    return True


def result_to_values(result: Dict) -> tuple:
    """Values for the table columns: url, status, code, response time, details, final URL."""
    code = result.get("status_code", "")
    try:
        code = int(float(code)) if _text(code) else ""
    except ValueError:
        code = _text(code)
    try:
        seconds = float(result.get("response_time", 0) or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    return (
        _text(result.get("url", "")),
        result_status(result).replace("_", " "),
        code if code else "",
        format_response_time(seconds * 1000) if code else "-",
        _text(result.get("error_message", result.get("error", ""))),
        _text(result.get("final_url", "")),
    )
