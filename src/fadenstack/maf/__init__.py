"""The agent as a Microsoft Agent Framework agent, and a Microsoft Agent Framework context provider called from the agent's own
loop. TypeScript: none. .NET: `Fadenstack.Agents` (`FadenstackAgent.Maf.cs`, `ContextProviderAdapter.cs`).

Needs the optional extra `maf` (`pip install "fadenstack-sdk[maf]"`): importing this package without it raises an `ImportError`.
`fadenstack.agents` never imports the framework; this package wraps a `FadenstackAgent` (`as_maf_agent`).
"""

from __future__ import annotations

import warnings
from importlib.util import find_spec

if find_spec("agent_framework") is None:  # pragma: no cover - the extra is installed in the test environment
    raise ImportError('fadenstack.maf needs the optional extra "maf": pip install "fadenstack-sdk[maf]".')

with warnings.catch_warnings():
    # The framework imports OpenTelemetry's `_logs` module, which warns that it is deprecated: not ours to act on, and a host
    # that turns warnings into errors must still be able to import this package.
    warnings.filterwarnings("ignore", message="The opentelemetry._logs module is deprecated", category=DeprecationWarning)
    from fadenstack.maf.agent import (
        OUTCOME_PROPERTY,
        RESULT_PROPERTY,
        SESSION_ID_KEY,
        FadenstackAgentSession,
        FadenstackMafAgent,
        as_maf_agent,
    )
    from fadenstack.maf.context_provider import ContextProviderAdapter

__all__ = [
    "OUTCOME_PROPERTY",
    "RESULT_PROPERTY",
    "SESSION_ID_KEY",
    "ContextProviderAdapter",
    "FadenstackAgentSession",
    "FadenstackMafAgent",
    "as_maf_agent",
]
