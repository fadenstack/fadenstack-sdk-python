"""TypeScript: `test/stores.test.ts`.

The `IndexedDbApprovalStore` case and the two `IndexedDbSessionStore` cases are in `test_approval_store.py` and
`test_file_session_store.py` (the device's stores are files; those files have the same cases under the same names). The
`EventQueue` and `checkArguments` cases are ported here under their TypeScript names, beside the Python-only cases in
`test_event_queue.py` and `test_tools_unit.py`.
"""

from __future__ import annotations

import pytest

from fadenstack.agents.event_queue import EventQueue
from fadenstack.agents.tools import check_arguments
from fadenstack.client import JsonSchema


class TestEventQueue:
    async def test_hands_over_items_in_order_then_the_end_or_the_error(self) -> None:
        queue = EventQueue[int]()
        queue.push(1)
        queue.push(2)
        queue.end()
        assert [n async for n in queue] == [1, 2]

        failing = EventQueue[int]()
        failing.push(1)
        failing.end(RuntimeError("boom"))
        seen: list[int] = []

        async def drain() -> None:
            async for n in failing:
                seen.append(n)

        with pytest.raises(RuntimeError, match="boom"):
            await drain()
        assert seen == [1]


class TestCheckArguments:
    def test_accepts_good_arguments_and_names_what_is_wrong_with_bad_ones(self) -> None:
        schema = JsonSchema(
            type="object",
            properties={
                "page": JsonSchema(type="integer"),
                "mode": JsonSchema(type="string", enum=["a", "b"]),
                "tags": JsonSchema(type="array"),
            },
            required=["page"],
            additionalProperties=False,
        )
        assert check_arguments(schema, {"page": 3, "mode": "a", "tags": []}) is None
        assert check_arguments(schema, {"page": 1.5, "mode": "c", "extra": 1}) == (
            "Invalid arguments: 'page' must be integer; 'mode' must be one of \"a\", \"b\"; 'extra' is not a parameter."
        )
        assert check_arguments(schema, {}) == "Invalid arguments: 'page' is required."
