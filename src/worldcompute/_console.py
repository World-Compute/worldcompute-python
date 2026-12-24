"""Terminal output settings for the SDK's examples, not library callers."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from collections.abc import Iterator


@contextmanager
def livekit_console_logs(*, verbose: bool) -> Iterator[None]:
    """Hide native LiveKit warning chatter in the CLI while retaining errors."""
    logger = logging.getLogger("livekit")
    previous_level = logger.level
    if not verbose:
        logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        logger.setLevel(previous_level)
