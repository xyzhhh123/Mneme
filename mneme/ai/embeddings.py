"""Harness-neutral embedding provider used by optional semantic retrieval."""

from __future__ import annotations

import json
import math
import re
import time
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol


_SAFE_CODE = re.compile(r"[^A-Za-z0-9_.-]")


class EmbeddingUnavailable(RuntimeError):
    """The embedding provider cannot return trustworthy vectors."""


class EmbeddingProvider(Protocol):
    """Minimal embedding contract owned by the memory AI layer."""

    identity: str
    dimensions: int

    def embed(
        self,
        texts: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[tuple[float, ...], ...]:
        ...

    def embed_query(
        self,
        text: str,
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[float, ...]:
        ...

    def embed_documents(
        self,
        texts: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[tuple[float, ...], ...]:
        ...


@dataclass(frozen=True, slots=True)
class OpenAICompatEmbeddingProvider:
    """Generic OpenAI-compatible `/embeddings` adapter."""

    model: str
    dimensions: int
    base_url: str
    api_key: str | None = None
    batch_size: int = 16
    max_batch_chars: int = 24_000
    timeout_seconds: float = 20.0
    provider_namespace: str = "openai_compatible"
    representation_version: str = "v1"
    query_prefix: str = ""
    document_prefix: str = ""

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("embedding model must be non-empty")
        if self.dimensions < 1:
            raise ValueError("embedding dimensions must be positive")
        if not self.base_url.strip():
            raise ValueError("embedding base_url must be non-empty")
        if self.batch_size < 1 or self.batch_size > 128:
            raise ValueError("embedding batch_size must be between 1 and 128")
        if self.max_batch_chars < 1:
            raise ValueError("embedding max_batch_chars must be positive")
        if self.timeout_seconds <= 0:
            raise ValueError("embedding timeout_seconds must be positive")
        if not self.provider_namespace.strip():
            raise ValueError("embedding provider_namespace must be non-empty")
        if not self.representation_version.strip():
            raise ValueError("embedding representation_version must be non-empty")

    @property
    def identity(self) -> str:
        return (
            f"{self.provider_namespace}:{self.model}:"
            f"{self.dimensions}:{self.representation_version}"
        )

    def embed_query(
        self,
        text: str,
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[float, ...]:
        if not isinstance(text, str) or not text.strip():
            raise EmbeddingUnavailable("query text must be non-empty")
        return self.embed(
            (self.query_prefix + text,),
            timeout_seconds=timeout_seconds,
        )[0]

    def embed_documents(
        self,
        texts: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[tuple[float, ...], ...]:
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise EmbeddingUnavailable("document text must be non-empty")
        return self.embed(
            tuple(self.document_prefix + text for text in texts),
            timeout_seconds=timeout_seconds,
        )

    def embed(
        self,
        texts: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[tuple[float, ...], ...]:
        if not texts:
            return ()
        vectors: list[tuple[float, ...]] = []
        batches: list[tuple[str, ...]] = []
        batch: list[str] = []
        batch_chars = 0
        for text in texts:
            text_chars = len(text)
            if batch and (
                len(batch) >= self.batch_size
                or batch_chars + text_chars > self.max_batch_chars
            ):
                batches.append(tuple(batch))
                batch = []
                batch_chars = 0
            batch.append(text)
            batch_chars += text_chars
        if batch:
            batches.append(tuple(batch))
        for batch in batches:
            vectors.extend(
                self._embed_batch(
                    batch,
                    timeout_seconds=(
                        self.timeout_seconds
                        if timeout_seconds is None
                        else min(self.timeout_seconds, timeout_seconds)
                    ),
                )
            )
        return tuple(vectors)

    def _embed_batch(
        self,
        texts: tuple[str, ...],
        *,
        timeout_seconds: float,
    ) -> tuple[tuple[float, ...], ...]:
        payload = json.dumps(
            {
                "model": self.model,
                "input": list(texts),
                "dimensions": self.dimensions,
                "encoding_format": "float",
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            self.base_url.rstrip("/") + "/embeddings",
            data=payload,
            headers=headers,
            method="POST",
        )
        last_error: Exception | None = None
        status = 0
        body = b""
        deadline = time.monotonic() + timeout_seconds
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                with urllib.request.urlopen(request, timeout=remaining) as response:
                    status = response.status
                    body = response.read()
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(
                        min(
                            0.5 * (2**attempt),
                            max(0.0, deadline - time.monotonic()),
                        )
                    )
        if last_error is not None:
            raise EmbeddingUnavailable(
                f"embedding request failed: {type(last_error).__name__}"
            ) from None
        try:
            payload_obj = json.loads(body)
        except (TypeError, ValueError):
            raise EmbeddingUnavailable(
                f"embedding HTTP {status}: reply is not JSON"
            ) from None
        if not isinstance(payload_obj, dict):
            raise EmbeddingUnavailable(
                f"embedding HTTP {status}: unexpected reply shape"
            )
        if status != 200 or "error" in payload_obj:
            raise EmbeddingUnavailable(
                f"embedding HTTP {status}{_error_code(payload_obj)}"
            )
        data = payload_obj.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise EmbeddingUnavailable("embedding reply has an invalid data list")
        output: list[tuple[float, ...] | None] = [None] * len(texts)
        for item in data:
            if not isinstance(item, dict):
                raise EmbeddingUnavailable("embedding reply contains a non-object item")
            index = item.get("index")
            if type(index) is not int or not 0 <= index < len(texts):
                raise EmbeddingUnavailable("embedding reply has an invalid index")
            if output[index] is not None:
                raise EmbeddingUnavailable("embedding reply repeats an index")
            output[index] = _unit_vector(item.get("embedding"), self.dimensions)
        if any(item is None for item in output):
            raise EmbeddingUnavailable("embedding reply is missing a vector")
        return tuple(item for item in output if item is not None)


def _unit_vector(value: Any, dimensions: int) -> tuple[float, ...]:
    if not isinstance(value, list) or len(value) != dimensions:
        raise EmbeddingUnavailable(
            f"embedding vector dimension does not match {dimensions}"
        )
    if any(type(item) not in (int, float) for item in value):
        raise EmbeddingUnavailable("embedding vector has a non-numeric component")
    try:
        vector = tuple(float(item) for item in value)
    except (TypeError, ValueError, OverflowError):
        raise EmbeddingUnavailable("embedding vector has a non-numeric component") from None
    if any(not math.isfinite(item) for item in vector):
        raise EmbeddingUnavailable("embedding vector contains NaN or infinity")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm <= 0:
        raise EmbeddingUnavailable("embedding vector cannot be normalized")
    return tuple(item / norm for item in vector)


def _error_code(payload: dict[str, Any]) -> str:
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if code is None:
        return ""
    return f" ({_SAFE_CODE.sub('', str(code))[:40]})"
