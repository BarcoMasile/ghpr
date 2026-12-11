"""Fatal error types and reporting helpers for ghpr."""

from __future__ import annotations

import json
import sys


class FatalError(Exception):
    """Fatal configuration, GitHub API, tmux, or CLI error (exit code 2)."""


def emit_fatal(message: str, output_format: str = "text") -> int:
    if output_format == "json":
        print(json.dumps({"error": message}, indent=2, ensure_ascii=False))
    else:
        sys.stderr.write(f"[ghpr] Error: {message}\n")
    return 2
