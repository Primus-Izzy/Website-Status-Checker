"""
Tkinter desktop GUI for Website Status Checker (``wsc-desktop``).

The widgets need Tkinter; the controllers, models and utilities do not,
so they can be imported and tested on systems without a display.
"""

from website_status_checker import __version__

__all__ = ["__version__"]
