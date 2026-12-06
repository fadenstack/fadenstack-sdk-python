"""The Fadenstack SDK for Python. The parts live in subpackages: `fadenstack.client`, `fadenstack.agents`, and the
modules (`fadenstack.mcp`, `fadenstack.skills`, `fadenstack.provenance`). Nothing is imported eagerly here.
"""

from fadenstack._version import __version__

__all__ = ["__version__"]
