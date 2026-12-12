from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

ErrorT = TypeVar("ErrorT", bound=Exception)


@contextmanager
def translate_errors(
    exception_types: type[ErrorT] | tuple[type[ErrorT], ...],
    convert: Callable[[ErrorT], Exception],
) -> Iterator[None]:
    try:
        yield
    except exception_types as exc:
        raise convert(exc) from exc
