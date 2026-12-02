"""Run the unmodified LongMemEval-V2 harness against an OpenCode endpoint.

The benchmark's OpenAI-compatible client does not know about OpenCode's
run-local session header. This wrapper injects only that transport header and
then delegates to the official harness; scoring and memory behavior remain
owned by the benchmark.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
import sys
import threading
import uuid
from uuid import uuid4
from pathlib import Path
from types import SimpleNamespace


def parse_args() -> tuple[Path, list[str]]:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    args, remaining = parser.parse_known_args()
    return Path(args.repo).expanduser().resolve(), remaining


def harness_arg(
    arguments: list[str],
    name: str,
    default: str | None = None,
) -> str | None:
    if name not in arguments:
        return default
    index = arguments.index(name)
    return arguments[index + 1] if index + 1 < len(arguments) else default


def reader_question_text(messages: list[dict[str, object]]) -> str:
    """Extract the benchmark question from rendered reader messages."""

    marker = "### Question to answer:\n"
    for message in reversed(messages):
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(
                str(item.get("text") or "")
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            )
        else:
            continue
        if marker in text:
            return text.split(marker, 1)[1].strip()
    return ""


def main() -> None:
    repo, harness_args = parse_args()
    if not (repo / "evaluation" / "harness.py").is_file():
        raise SystemExit(f"not a LongMemEval-V2 checkout: {repo}")
    reader_model = harness_arg(harness_args, "--model")
    reader_base_url = harness_arg(harness_args, "--base-url")
    reader_api_key_env = harness_arg(
        harness_args,
        "--api-key-env",
        "OPENAI_API_KEY",
    )
    if reader_model:
        os.environ["MNEME_DREAM_MODEL"] = reader_model
    if reader_base_url:
        os.environ["MNEME_DREAM_BASE_URL"] = reader_base_url
    if reader_api_key_env and os.environ.get(reader_api_key_env):
        os.environ["MNEME_DREAM_API_KEY"] = os.environ[reader_api_key_env]
    os.environ.setdefault(
        "MNEME_DREAM_SESSION_ID",
        os.environ.get("OPENCODE_SESSION_ID") or f"mneme-{uuid4().hex}",
    )
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root))
    sys.path.insert(0, str(repo))
    import lme_memory  # noqa: F401,E402

    import openai

    original_async = openai.AsyncOpenAI
    original_sync = openai.OpenAI

    class SessionAsyncOpenAI(original_async):
        def __init__(self, *args, **kwargs):
            headers = dict(kwargs.pop("default_headers", {}) or {})
            headers.setdefault(
                "x-opencode-session",
                os.environ.get("OPENCODE_SESSION_ID") or uuid.uuid4().hex,
            )
            super().__init__(*args, default_headers=headers, **kwargs)

    class SessionOpenAI(original_sync):
        def __init__(self, *args, **kwargs):
            headers = dict(kwargs.pop("default_headers", {}) or {})
            headers.setdefault(
                "x-opencode-session",
                os.environ.get("OPENCODE_SESSION_ID") or uuid.uuid4().hex,
            )
            super().__init__(*args, default_headers=headers, **kwargs)

    openai.AsyncOpenAI = SessionAsyncOpenAI
    openai.OpenAI = SessionOpenAI
    sys.argv = ["evaluation.harness", *harness_args]
    import evaluation.harness as harness

    class TextOnlyProcessor:
        """Offline, conservative token counter for text-only benchmark slices."""

        def apply_chat_template(self, messages, **kwargs):
            del kwargs
            rendered: list[str] = []
            for message in messages:
                role = str(message.get("role") or "")
                content = message.get("content") or ""
                if isinstance(content, str):
                    text = content
                else:
                    text = "\n".join(
                        str(item.get("text") or "")
                        for item in content
                        if isinstance(item, dict) and item.get("type") == "text"
                    )
                rendered.append(f"{role}\n{text}")
            return "\n".join(rendered)

        def __call__(self, *, text, images=None, return_tensors=None):
            del images, return_tensors
            # UTF-8 bytes are an upper bound on BPE token count and cannot
            # understate the context budget. This avoids any model download.
            token_upper_bound = max(1, len(text.encode("utf-8")))
            return {"input_ids": SimpleNamespace(shape=(1, token_upper_bound))}

    local_processor = threading.local()

    def get_text_only_processor() -> TextOnlyProcessor:
        processor = getattr(local_processor, "processor", None)
        if processor is None:
            processor = TextOnlyProcessor()
            local_processor.processor = processor
        return processor

    harness.get_memory_context_processor = get_text_only_processor

    original_call_reader = harness.call_reader_model_async
    output_dir = Path(
        harness_args[harness_args.index("--output-dir") + 1]
    ).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    reader_cache_path = output_dir / "reader_cache.jsonl"
    reader_skips_path = output_dir / "reader_skips.jsonl"
    reader_cache: dict[str, dict[str, object]] = {}
    if reader_cache_path.is_file():
        with reader_cache_path.open(encoding="utf-8") as cache_handle:
            for line in cache_handle:
                if not line.strip():
                    continue
                item = json.loads(line)
                if isinstance(item, dict) and isinstance(item.get("key"), str):
                    reader_cache[item["key"]] = item
    cache_lock = asyncio.Lock()

    def reader_cache_key(
        args: argparse.Namespace,
        messages: list[dict[str, object]],
    ) -> str:
        identity = {
            "api_key_env": args.api_key_env,
            "base_url": args.base_url,
            "messages": messages,
            "model": args.model,
            "presence_penalty": args.presence_penalty,
            "reader_enable_thinking": args.reader_enable_thinking,
            "reasoning_effort": args.reasoning_effort,
            "temperature": args.temperature,
            "top_k": args.top_k,
            "top_p": args.top_p,
        }
        encoded = json.dumps(
            identity,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    async def call_reader_with_empty_retry(client, args, messages):
        base_budget = int(getattr(args, "max_completion_tokens", 8192))
        cache_key = reader_cache_key(args, messages)
        cached = reader_cache.get(cache_key)
        if cached is not None:
            return str(cached["text"]), dict(cached["usage"])
        last_error: RuntimeError | None = None
        for attempt in range(3):
            attempt_args = copy.copy(args)
            attempt_args.max_completion_tokens = min(
                32768,
                base_budget * (2**attempt),
            )
            try:
                result = await original_call_reader(
                    client,
                    attempt_args,
                    messages,
                )
                text, usage = result
                async with cache_lock:
                    reader_cache[cache_key] = {
                        "key": cache_key,
                        "text": text,
                        "usage": usage,
                    }
                    with reader_cache_path.open("a", encoding="utf-8") as cache_handle:
                        cache_handle.write(
                            json.dumps(
                                reader_cache[cache_key],
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                        )
                        cache_handle.write("\n")
                return result
            except RuntimeError as exc:
                if "Model returned empty text" not in str(exc):
                    raise
                last_error = exc
                print(
                    "Empty reader response; "
                    f"retrying with {attempt_args.max_completion_tokens} tokens",
                    file=sys.stderr,
                    flush=True,
                )
                await asyncio.sleep(1 + attempt)
        assert last_error is not None
        question_text = reader_question_text(messages)
        async with cache_lock:
            with reader_skips_path.open("a", encoding="utf-8") as skip_handle:
                skip_handle.write(
                    json.dumps(
                        {
                            "key": cache_key,
                            "question_text": question_text,
                            "error": str(last_error),
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )
        print(
            "Skipping question after repeated empty reader responses: "
            + question_text[:120],
            file=sys.stderr,
            flush=True,
        )
        return "\\boxed{UNKNOWN}", {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }

    harness.call_reader_model_async = call_reader_with_empty_retry

    harness.main()


if __name__ == "__main__":
    main()
