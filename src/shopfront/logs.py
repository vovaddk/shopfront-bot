"""Errors in the log without what they say.

The text of an exception can hold somebody's data: PostgreSQL quotes the row it refused, pydantic
quotes the value. The type and the place are enough to find the mistake.
"""

import traceback


def where(error: BaseException) -> str:
    return f"{type(error).__name__}\n{''.join(traceback.format_tb(error.__traceback__))}"
