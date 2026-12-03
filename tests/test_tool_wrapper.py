"""The wrapper every tool goes through: errors become answers, and every finished answer is read fresh."""

from __future__ import annotations

from test_lighting_service import build

from zwcad_standard_mcp.errors import ValidationError
from zwcad_standard_mcp.tools.common import invoke


class Holder:
    """Stands in for a service: a bound method plus the adapter it reads through."""

    def __init__(self, adapter, answer=None, error: Exception | None = None) -> None:
        self.adapter = adapter
        self._answer, self._error = answer, error

    def ask(self) -> dict:
        if self._error is not None:
            raise self._error
        return self._answer


def test_a_finished_answer_releases_what_was_read() -> None:
    service, adapter = build()
    result = invoke(service.count_blocks_by_area, ["LUM-*"], "ZONES")
    assert result["complete"] is True and adapter.readings_released == 1
    invoke(service.find_text, "101")
    assert adapter.readings_released == 2


def test_an_unfinished_answer_keeps_what_was_read_so_the_next_call_continues() -> None:
    _, adapter = build()
    for unfinished in (
        {"success": True, "complete": False},
        {"success": True, "complete": True, "nested_complete": False},
        {"success": True, "summary": {"complete": False}},
        {"success": False, "code": "INCOMPLETE", "complete": False},
    ):
        assert invoke(Holder(adapter, unfinished).ask) == unfinished
    assert adapter.readings_released == 0


def test_an_answer_without_a_completeness_flag_is_finished() -> None:
    _, adapter = build()
    invoke(Holder(adapter, {"success": True, "data": []}).ask)
    assert adapter.readings_released == 1


def test_an_error_releases_what_was_read() -> None:
    _, adapter = build()
    refused = invoke(Holder(adapter, error=ValidationError("no")).ask)
    assert refused["success"] is False and refused["code"] == "VALIDATION_ERROR"
    crashed = invoke(Holder(adapter, error=RuntimeError("boom")).ask)
    assert crashed["code"] == "UNEXPECTED_ERROR"
    assert adapter.readings_released == 2


def test_a_plain_function_still_works() -> None:
    assert invoke(lambda: {"success": True}) == {"success": True}


def test_a_failing_release_does_not_spoil_the_answer() -> None:
    _, adapter = build()

    def broken() -> None:
        raise RuntimeError("release failed")

    adapter.release_readings = broken
    assert invoke(Holder(adapter, {"success": True}).ask) == {"success": True}


class Question:
    """A read that never finishes, to see what the wrapper does around it."""

    def __init__(self, adapter) -> None:
        self.adapter = adapter

    def ask(self, what: str = "a", limit: int = 1) -> dict:
        return {"success": True, "complete": False}


def test_the_same_question_again_continues_the_unfinished_read() -> None:
    _, adapter = build()
    question = Question(adapter)
    for _call in range(3):
        invoke(question.ask, "rooms", limit=5)
    assert adapter.readings_released == 0


def test_another_question_does_not_continue_an_unfinished_read() -> None:
    service, adapter = build()
    question = Question(adapter)
    invoke(question.ask, "rooms")
    invoke(question.ask, "lengths")  # same tool, other arguments: a new question
    assert adapter.readings_released == 1
    invoke(service.find_text, "101")  # another tool: released before it reads, and after its answer
    assert adapter.readings_released == 3
