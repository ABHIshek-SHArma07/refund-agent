"""Keep console output alive on Windows.

Model text can contain characters the Windows console cannot encode (a
non-breaking hyphen, a curly quote, an arrow). Printing one raises
UnicodeEncodeError and kills whatever was running, so every entry point calls
`safe_streams()` first: bad characters are replaced, not fatal.

`uv run refund-agent`, the demo window, the web UI and the demo runner all use
this, so the rule lives in one place.
"""

from __future__ import annotations

import sys


def safe_streams() -> None:
    """Replace unencodable characters instead of raising on print()."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
