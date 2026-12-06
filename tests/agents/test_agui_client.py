"""The golden AG-UI streams read by a client. TypeScript: `test/aguiClient.test.ts`: `@ag-ui/client`'s `HttpAgent`, an
off-the-shelf client, reads the golden streams from a local HTTP server; it checks the order and the schema of every event.

Adaptation: the Python `ag-ui-protocol` package has the event models (`ag_ui.core`) and the encoder, but no client. Every line of
the golden files is parsed into the matching `ag_ui.core` event model (as `test_agui.py` does for what the translator emits), and
a small client of the tests (`Client`) builds the messages the way `HttpAgent` does from the events; the cases then expect what
the TypeScript cases expect. There is no server on 127.0.0.1: the lines are read from the files.

Not portable: reading over HTTP with `HttpAgent` itself (`@ag-ui/client` has no Python counterpart), `onCustomEvent` and
`onRunErrorEvent` as subscriber callbacks (the `Client` collects them).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ag_ui import core
from pydantic import TypeAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "agui"
CORE_EVENT: TypeAdapter[Any] = TypeAdapter(core.Event)


class Message:
    def __init__(
        self, role: str, content: str = "", tool_calls: list[dict[str, str]] | None = None, tool_call_id: str | None = None
    ):
        self.role = role
        self.content = content
        self.tool_calls: list[dict[str, str]] = tool_calls or []
        self.tool_call_id = tool_call_id


class Client:
    """What `@ag-ui/client` keeps of a run: the new messages, the custom events and the run errors."""

    def __init__(self) -> None:
        self.messages: list[Message] = []
        self.custom: list[str] = []
        self.errors: list[str] = []
        self._open: dict[str, Message] = {}
        self._calls: dict[str, dict[str, str]] = {}

    def read(self, name: str) -> Client:
        with open(FIXTURES / f"{name}.jsonl", encoding="utf-8") as stream:
            for line in stream.read().split("\n"):
                if line:
                    self.apply(CORE_EVENT.validate_python(json.loads(line)))  # every event must be one of the core's
        return self

    def apply(self, event: Any) -> None:
        kind = event.type.value
        if kind in ("TEXT_MESSAGE_START", "REASONING_MESSAGE_START"):
            message = Message("assistant" if kind.startswith("TEXT") else "reasoning")
            self._open[event.message_id] = message
            self.messages.append(message)
        elif kind in ("TEXT_MESSAGE_CONTENT", "REASONING_MESSAGE_CONTENT"):
            self._open[event.message_id].content += event.delta
        elif kind == "TOOL_CALL_START":
            call = {"id": event.tool_call_id, "name": event.tool_call_name, "arguments": ""}
            self._calls[event.tool_call_id] = call
            holder = Message("assistant", tool_calls=[call])
            self.messages.append(holder)
        elif kind == "TOOL_CALL_ARGS":
            self._calls[event.tool_call_id]["arguments"] += event.delta
        elif kind == "TOOL_CALL_RESULT":
            self.messages.append(Message("tool", event.content, tool_call_id=event.tool_call_id))
        elif kind == "CUSTOM":
            self.custom.append(event.name)
        elif kind == "RUN_ERROR":
            self.errors.append(event.message)

    def texts(self, role: str) -> list[str]:
        return [m.content for m in self.messages if m.role == role and m.content]

    def call(self, call_id: str) -> dict[str, str] | None:
        return next((c for m in self.messages for c in m.tool_calls if c["id"] == call_id), None)


class TestTheGoldenAgUiStreamsInAClient:
    def test_text_the_assistant_text_and_the_reasoning_arrive(self) -> None:
        client = Client().read("text")
        assert client.texts("assistant") == ['Hello <b>world</b> & "all" - café\nBye']
        assert client.texts("reasoning") == ["Greeting the user."]

    def test_tool_the_call_with_its_arguments_and_its_result(self) -> None:
        client = Client().read("tool")
        call = client.call("call-1")
        assert call is not None
        assert call["name"] == "read_page"
        assert json.loads(call["arguments"]) == {"page": 7, "note": "a<b"}
        [result] = [m for m in client.messages if m.role == "tool"]
        assert result.content == "Table T1, 4 rows"
        assert result.tool_call_id == "call-1"
        assert "Let me look." in client.texts("assistant")
        assert "Four rows." in client.texts("assistant")

    def test_approval_the_interrupt_and_the_resumed_run_are_accepted_the_result_arrives(self) -> None:
        client = Client().read("approval")
        call = client.call("call-2")
        assert call is not None
        assert call["name"] == "delete_page"
        assert json.loads(call["arguments"]) == {"page": 8}
        [result] = [m for m in client.messages if m.role == "tool"]
        assert result.content == "deleted"
        assert "Deleted." in client.texts("assistant")

    def test_notice_the_faden_custom_events_and_the_blocked_run_are_accepted(self) -> None:
        assert Client().read("notice").custom == ["faden.citations", "faden.notice"]

    def test_error_the_partial_text_arrives_and_run_error_reaches_the_client_as_an_error_event(self) -> None:
        client = Client().read("error")
        assert client.errors == ["The model call failed."]
        assert client.texts("assistant") == ["Partial"]
