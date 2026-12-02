"""Self-contained AI transport used by the memory system."""

from .base import ModelSpec, Provider, Request, ToolSpec
from .embeddings import (
    EmbeddingProvider,
    EmbeddingUnavailable,
    OpenAICompatEmbeddingProvider,
)
from .providers import create_provider
from .types import (
    AssistantMessage,
    Message,
    StreamDone,
    StreamError,
    TextBlock,
    Usage,
    UserMessage,
)

__all__ = [
    "AssistantMessage",
    "EmbeddingProvider",
    "EmbeddingUnavailable",
    "Message",
    "ModelSpec",
    "OpenAICompatEmbeddingProvider",
    "Provider",
    "Request",
    "StreamDone",
    "StreamError",
    "TextBlock",
    "ToolSpec",
    "Usage",
    "UserMessage",
    "create_provider",
]
