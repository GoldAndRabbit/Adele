"""Cache parsed review metadata, invalidating it when the file changes.

The review workspace lives on an external disk. Reopening thousands of small
JSON files on every index refresh is much slower than checking their versions.
Callers receive independent objects because some response builders add fields.
"""
from workflow.live.paths import _load_json as _load, read_json  # noqa: F401
