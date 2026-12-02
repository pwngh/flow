"""No payloads in logs.

Flow's own log lines carry ids, sizes, counts and timings. ``PayloadFilter``
enforces that on every handler it is installed on: numbers pass; a string
argument passes only if it is wrapped in ``Safe`` (Flow's own short labels,
such as an exception's type name); everything else, bytes included, is
replaced; exception text is dropped (it can quote data). A message is kept
only if its template is a ``Template`` (Flow's own fixed strings); any other
message, from Flow or a library, may be preformatted with data, so only the
logger's name and level are kept.
"""

from __future__ import annotations

import logging


class Safe(str):
    """A log argument known to hold no payload."""


class Template(str):
    """A fixed log message template, known to hold no payload."""


class PayloadFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            args = record.args if isinstance(record.args, tuple) else (record.args,)
            record.args = tuple(_safe(a) for a in args)
        if not isinstance(record.msg, Template):
            record.msg, record.args = f"[a log message from {record.name} was dropped: it may hold data]", ()
        if record.exc_info:
            record.msg = f"{record.msg} ({record.exc_info[0].__name__})"
            record.exc_info = None
            record.exc_text = None
        record.stack_info = None
        return True


def _safe(arg):
    if isinstance(arg, Safe):
        return arg
    if isinstance(arg, (bool, int, float, type(None))):
        return arg
    if isinstance(arg, (bytes, bytearray, memoryview)):
        return f"[{len(arg)} bytes]"
    return "[omitted]"


def setup(level: int = logging.WARNING) -> None:
    """Log to standard error through the filter, for ``flow gateway`` and
    ``flow recorder``. Every handler on the root logger gets the filter."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for handler in root.handlers:
        if not any(isinstance(f, PayloadFilter) for f in handler.filters):
            handler.addFilter(PayloadFilter())
