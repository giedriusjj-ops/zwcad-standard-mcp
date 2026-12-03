from __future__ import annotations

import logging
import weakref
from collections.abc import Callable
from typing import Any

from zwcad_standard_mcp.errors import ZWCADMCPError

logger = logging.getLogger(__name__)

# Per adapter: the question whose answer was unfinished, so that only the same question continues it.
_unfinished_question: weakref.WeakKeyDictionary[Any, tuple[str, str, str]] = weakref.WeakKeyDictionary()


def _unfinished(result: Any) -> bool:
    """True when the answer says the drawing has not been read to the end yet."""
    if not isinstance(result, dict):
        return False
    for key, value in result.items():
        if key.endswith("complete") and value is False:
            return True
        if isinstance(value, dict) and value.get("complete") is False:
            return True
    return False


def _adapter_of(fn: Callable[..., dict]) -> Any:
    return getattr(getattr(fn, "__self__", None), "adapter", None)


def _release(fn: Callable[..., dict]) -> None:
    """Have the adapter forget what it read, so the next question reads the drawing as it is then."""
    adapter = _adapter_of(fn)
    release = getattr(adapter, "release_readings", None)
    if not callable(release):
        return
    try:
        release()
    except Exception:  # the answer is already made; a failed clean-up must not replace it
        logger.exception("release_readings_failed")


def invoke(fn: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
    """Run one tool call and turn errors into answers.

    What the adapter has read from the drawing is kept only while an answer is
    unfinished (``complete`` is false), and only for the same question: the
    same tool called again with the same arguments continues the read. After
    every finished answer, after every error, and before any other question,
    it is released: the person may have edited the drawing by hand in the
    meantime, and a number from before that edit would be wrong without any
    sign of it.
    """
    adapter = _adapter_of(fn)
    question = (getattr(fn, "__qualname__", repr(fn)), repr(args), repr(sorted(kwargs.items())))
    tracked = adapter is not None and callable(getattr(adapter, "release_readings", None))
    if tracked:
        waiting = _unfinished_question.pop(adapter, None)
        if waiting is not None and waiting != question:
            _release(fn)
    try:
        result = fn(*args, **kwargs)
    except ZWCADMCPError as exc:
        logger.warning("tool_error code=%s error=%s", exc.code, exc)
        _release(fn)
        return exc.as_dict()
    except Exception as exc:  # defensive boundary for COM failures
        logger.exception("unexpected_tool_error")
        _release(fn)
        return {
            "success": False,
            "code": "UNEXPECTED_ERROR",
            "error": str(exc),
        }
    if not _unfinished(result):
        _release(fn)
    elif tracked:
        _unfinished_question[adapter] = question
    return result
