"""Test doubles shared by the engine tests: a fake model call that answers from a script.

Unit tests never call the API (CLAUDE.md): read.ModelReader takes its model call as an argument, and the tests
pass a FakeModel. It answers each prompt by the id of the row the prompt is about, records every call, and can
refuse or raise on demand. Imported by test_read.py and test_run.py (`from fakes import FakeModel`).
"""
import copy
import re

from read import CallResult

# Token counts every fake call reports, so cost and logging code has numbers to sum.
USAGE = {"input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 0, "cache_write_tokens": 0}


def row_id(messages):
    """The id of the row a prompt is about: the first "id" after 'Row:' in the first user message."""
    return re.search(r'Row:\n\{\n  "id": "([^"]+)"', messages[0]["content"]).group(1)


class FakeModel:
    """A stand-in for the model call: answers from a {row id: reading or list of readings} script (a list is
    one answer per attempt), records every call, and can raise or refuse on demand."""

    def __init__(self, answers, refuse=(), raise_with=None):
        """answers: {sid: reading | [reading, ...]}; refuse: sids to refuse; raise_with: exception to raise."""
        self.answers, self.refuse, self.raise_with = answers, set(refuse), raise_with
        self.calls = []

    def __call__(self, system, messages, schema):
        """One fake request: record it, then raise, refuse or answer."""
        sid = row_id(messages)
        self.calls.append({"sid": sid, "messages": messages, "system": system, "schema": schema})
        if self.raise_with:
            raise self.raise_with
        if sid in self.refuse:
            return CallResult(reading=None, stop_reason="refusal", request_id=f"req_{sid}", usage=dict(USAGE))
        a = self.answers.get(sid)
        if isinstance(a, list):
            a = a[min(sum(c["sid"] == sid for c in self.calls) - 1, len(a) - 1)]
        return CallResult(reading=copy.deepcopy(a), stop_reason="end_turn", request_id=f"req_{sid}",
                          usage=dict(USAGE), retries=1, fallbacks=0)
