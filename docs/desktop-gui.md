# Desktop GUI

A Tkinter window for checking files without a terminal or a web server.

```bash
pip install website-status-checker
wsc-desktop                       # or: python -m website_status_checker.desktop
```

Tkinter ships with the python.org installers for Windows and macOS. On
Debian/Ubuntu install `python3-tk`; on Fedora `python3-tkinter`. Without it,
`wsc-desktop` prints how to install it; the command-line tool works either way.
Both Tk 8.6 and Tk 9 are supported.

## Using it

1. **Browse...** (Ctrl+O) and pick a `.csv`, `.xlsx`, `.xls` or `.txt` file. The
   row count appears in the status bar and the URL column drop-down lists the
   file's columns, with the most likely one selected.
2. Adjust batch size (100-10,000), simultaneous requests (1-500), timeout
   (5-120 s), retries (0-10), whether inactive and failed rows are written, and
   TLS verification. Invalid values are reported before anything starts.
3. **Start Processing** (F5). Results are written next to the input as
   `NAME_results.csv` (CSV and text input) or `NAME_results.xlsx` (Excel input).
   The Progress tab shows counts, rate, elapsed time and time left.
4. **Pause** stops after the current batch; the button turns into **Resume**,
   which continues where it stopped. **Stop** (Esc) stops after the current
   batch and keeps the results so far; starting again checks the file from the
   beginning.
5. The Results tab shows a sortable table (click a heading) with a text filter
   and a status filter (Error covers errors, timeouts and invalid URLs).
   Right-click a row to copy it or open its URL. **Export Results...** (Ctrl+S)
   saves the table as CSV, Excel or JSON.
6. The Statistics tab summarises the run, including an error breakdown.

Settings and the window position are remembered in
`~/.website_status_checker/desktop_config.json`.

## Notes

- Checks run in a background thread with their own event loop; the window
  stays responsive. Closing the window during a run asks for confirmation.
- The desktop GUI uses the same engine as the command line, so results,
  columns, SSRF protection and resume behave the same way.
- Excel input is read into memory in one go; for very large lists prefer CSV.
