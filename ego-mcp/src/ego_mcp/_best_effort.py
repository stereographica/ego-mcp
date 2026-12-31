"""Steps a response can do without."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

logger = logging.getLogger(__name__)


@contextmanager
def best_effort(step: str) -> Iterator[None]:
    """Log a failure inside the block and carry on after it.

    For additions to a response that is complete without them: losing one line
    is better than losing the whole answer, but the log has to say why.
    """
    try:
        yield
    except Exception:
        logger.warning("Skipped %s", step, exc_info=True)
