"""Entry point of the desktop GUI (``wsc-desktop``)."""

import sys


def main() -> int:
    """Open the desktop window. Returns an exit code."""
    try:
        import tkinter as tk
    except ImportError:
        print(
            "The desktop GUI needs Tkinter, which this Python installation does not include.\n"
            "On Debian/Ubuntu install it with: sudo apt install python3-tk\n"
            "The command-line tool (website-status-checker) works without it.",
            file=sys.stderr,
        )
        return 1

    from website_status_checker.desktop.main_window import MainWindow

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Cannot open a window: {exc}\n(Is a display available?)", file=sys.stderr)
        return 1
    MainWindow(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
