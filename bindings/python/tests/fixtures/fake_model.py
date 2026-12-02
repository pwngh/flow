"""A fake model for replay tests: scripted answers, every request kept.

``FakeModel(answers)`` answers each ``create`` with the next item: a list
of content blocks (a ``tool_use`` block makes the stop reason ``tool_use``),
a whole answer dict, or an exception to raise. Tool use ids are made up
here, so they never equal the recorded ones. Nothing leaves the process.
"""

from __future__ import annotations

import copy
import itertools


class FakeModel:
    def __init__(self, answers, *, token_counts=None):
        self.answers = list(answers)
        self.requests: list[dict] = []
        self.counted: list[dict] = []
        self.token_counts = token_counts  # None: count_tokens unavailable; else a function or a number
        self._ids = itertools.count(1)

    def create(self, request: dict) -> dict:
        self.requests.append(copy.deepcopy(request))
        item = self.answers.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, dict):
            return item
        content = []
        for block in item:
            block = dict(block)
            if block.get("type") == "tool_use":
                block["id"] = f"toolu_candidate_{next(self._ids)}"
            content.append(block)
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        return {"type": "message", "role": "assistant", "model": request.get("model"), "content": content,
                "stop_reason": stop, "usage": {"input_tokens": 10, "output_tokens": 5}}

    def count_tokens(self, request: dict) -> int:
        self.counted.append(copy.deepcopy(request))
        if self.token_counts is None:
            raise RuntimeError("count_tokens is unavailable")
        return self.token_counts(request) if callable(self.token_counts) else self.token_counts
