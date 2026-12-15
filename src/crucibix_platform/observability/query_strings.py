"""Keep query strings out of the logs.

A query string carries what people typed: the name, email or phone number a list was searched by. The
structured request log leaves it out (see ``middleware.py``), but two libraries write whole URLs of
their own accord, and container logs outlive an erasure request:

* **uvicorn** prints the request line of every call (``uvicorn.access``), the URL of every WebSocket
  and the traceback of every unhandled error (``uvicorn.error``);
* **httpx** prints the URL of every call a service makes, and puts it in the text of its errors, which
  is how it reaches those tracebacks.

The lines stay, with their method, path and status; only what follows the ``?`` goes.
"""

from __future__ import annotations

import logging
import re

#: The loggers that write URLs. A filter acts only on the logger it is added to, not on its children,
#: so each is named.
URL_LOGGERS = ("uvicorn.access", "uvicorn.error", "httpx")

# The query string of an absolute URL inside a longer text. It runs to the next space, less a closing
# quote: a quote inside it (o'brien@example.com) does not end it.
_QUERY_IN_TEXT = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s?]*)\?\S*?(?=['\"]?(?:\s|$))", re.IGNORECASE)

_formatter = logging.Formatter()


def _without_query(arg: object) -> object:
    """``arg`` cut at its ``?``, if it has one. Anything else is returned as it is, type included."""
    if arg is None or isinstance(arg, int | float):
        return arg
    path, mark, _ = str(arg).partition("?")
    return path if mark else arg


class QueryStringFilter(logging.Filter):
    """Drops query strings from a record's arguments and traceback. Never drops the record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_without_query(arg) for arg in record.args)
        if record.exc_info and not record.exc_text:
            # Formatters print ``exc_text`` when it is set, rather than format the exception again.
            record.exc_text = _QUERY_IN_TEXT.sub(r"\1", _formatter.formatException(record.exc_info))
        return True


_filter = QueryStringFilter()


def drop_query_strings() -> None:
    """Add the filter to every logger that writes URLs. Safe to call more than once.

    Uvicorn sets up its loggers before it imports the app, so by the time a service calls this they
    are in place; setting them up again would replace their handlers but keep their filters.
    """
    for name in URL_LOGGERS:
        logging.getLogger(name).addFilter(_filter)


__all__ = ["QueryStringFilter", "URL_LOGGERS", "drop_query_strings"]
