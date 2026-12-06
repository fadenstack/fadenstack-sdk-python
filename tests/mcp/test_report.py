"""The server is told an address without what can hold a token. .NET: `McpProgressAndReportTests` (the reported address).

Not portable: `A_progress_older_than_the_last_one_forwarded_is_dropped` and
`Values_forwarded_from_many_threads_reach_the_host_in_order` test `McpProgressGate`, the forwarding of a call's
`progress` notifications to the host. This SDK's client does not subscribe to them (the `mcp` client's call is awaited
as a whole), so there is no gate and no host callback to test; threads do not apply to the event loop.
"""

from __future__ import annotations

import pytest

from fadenstack.mcp.module import _reported_address  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("url", "reported"),
    [
        ("https://mcp.example.com/mcp?token=s3cret#frag", "https://mcp.example.com/mcp"),
        ("https://anna:s3cret@mcp.example.com:8443/v1/mcp", "https://mcp.example.com:8443/v1/mcp"),
        ("http://127.0.0.1:3000/", "http://127.0.0.1:3000/"),
        ("http://[::1]:8080/mcp?x=1", "http://[::1]:8080/mcp"),
    ],
)
def test_the_reported_address_has_no_user_password_query_or_fragment(url: str, reported: str) -> None:
    assert _reported_address(url) == reported
