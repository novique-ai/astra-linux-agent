"""Process-level wiring: build the whole stack from an ``AgentConfig``."""

from .bootstrap import AgentStack, build_stack

__all__ = ["AgentStack", "build_stack"]
