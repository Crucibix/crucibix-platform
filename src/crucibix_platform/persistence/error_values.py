"""Keep the values of a failed statement out of the error's text.

A database error ends up in a traceback, and so in the container's log, which outlives an erasure
request. Its text repeats the row three times over:

* SQLAlchemy lists the statement's parameters (``[parameters: {'email': ...}]``);
* Postgres adds ``DETAIL: Key (email)=(...) already exists`` or the whole failing row, and SQLAlchemy
  copies that into its own message, whatever ``hide_parameters`` says;
* for input it could not read, Postgres quotes it: ``invalid input syntax for type uuid: "..."``.

What is left says what went wrong and where: the error's class, Postgres's message with the constraint
or column, and the SQL with its placeholders. The exception's other attributes are as they were, so
code can still read ``exc.orig.diag``.

Importing ``crucibix_platform.persistence``, which every service does for its tables, turns this on for
every engine in the process: API, relay, consumer, migration or one-off job.
"""

from __future__ import annotations

import re

from sqlalchemy import event
from sqlalchemy.engine import Engine, ExceptionContext
from sqlalchemy.exc import StatementError

#: SQLSTATE class "data exception". Only here does Postgres quote input; elsewhere it quotes names.
_DATA_EXCEPTION = "22"
_QUOTED = re.compile(r'".*"', re.DOTALL)


def _without_values(error: BaseException) -> str | None:
    """The first line of what Postgres said, with no input in it. None if Postgres did not say it."""
    message: str | None = getattr(getattr(error, "diag", None), "message_primary", None)
    if message is not None and (getattr(error, "sqlstate", None) or "").startswith(_DATA_EXCEPTION):
        return _QUOTED.sub('"..."', message)
    return message


def _drop_values(context: ExceptionContext) -> None:
    """``handle_error`` listener: rewrites the text of the driver's error and of SQLAlchemy's."""
    original, wrapped = context.original_exception, context.sqlalchemy_exception
    said, safe = str(original), _without_values(original)
    if safe is not None:
        original.args = (safe,)
    if isinstance(wrapped, StatementError):
        wrapped.hide_parameters = True
        if safe is not None:
            wrapped.args = tuple(
                arg.replace(said, safe) if isinstance(arg, str) else arg for arg in wrapped.args
            )


def drop_values_from_errors() -> None:
    """Do so for every engine, made before or after. Safe to call more than once."""
    if not event.contains(Engine, "handle_error", _drop_values):
        event.listen(Engine, "handle_error", _drop_values)


__all__ = ["drop_values_from_errors"]
