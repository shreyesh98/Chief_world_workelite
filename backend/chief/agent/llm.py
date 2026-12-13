"""Gemini client with timeouts, retries, circuit breakers and a model fallback chain.

The API key is read from .env (variable TEST_KEY by default) and is never logged or returned.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values

from . import resilience as rz

# Models offered in the UI (checked to work with this key). The first is the default.
MODELS = [
    "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro",
    "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
    "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash",
    "gemma-4-31b-it", "gemma-4-26b-a4b-it",
]
FALLBACK_CHAIN = ["gemini-2.5-flash", "gemini-3.1-flash-lite"]   # tried after the chosen model fails
REWRITE_MODEL = os.environ.get("CHIEF_REWRITE_MODEL", "gemini-3.1-flash-lite")  # small and fast
EMBED_MODEL = "gemini-embedding-001"
KEY_NAME = os.environ.get("CHIEF_KEY_NAME", "TEST_KEY")
NO_SYSTEM_INSTRUCTION = {"gemini-2.5-flash-lite"}  # this key gets a 400 for a separate system instruction
TIMEOUT_MS = int(os.environ.get("CHIEF_LLM_TIMEOUT_MS", "25000"))


class NoKey(RuntimeError):
    pass


def _find_key() -> str | None:
    if os.environ.get(KEY_NAME):
        return os.environ[KEY_NAME]
    here = Path(__file__).resolve()
    for folder in [Path.cwd(), *here.parents]:
        env = folder / ".env"
        if env.is_file():
            value = dotenv_values(env).get(KEY_NAME)
            if value:
                return value
    return None


@lru_cache(maxsize=1)
def client():
    from google import genai
    from google.genai import types

    key = _find_key()
    if not key:
        raise NoKey(f"{KEY_NAME} not found in the environment or any .env above the backend")
    return genai.Client(api_key=key, http_options=types.HttpOptions(timeout=TIMEOUT_MS))


def default_model() -> str:
    return os.environ.get("CHIEF_MODEL", MODELS[0])


def available() -> bool:
    return _find_key() is not None


def generate(model: str, contents, config, deadline: rz.Deadline | None = None) -> tuple[object, str, list[str]]:
    """Try `model`, then the fallback chain. Returns (response, model_used, notes about what failed)."""
    notes: list[str] = []
    chain = [model] + [m for m in FALLBACK_CHAIN if m != model]
    for m in chain:
        try:
            resp, tries = rz.call(f"llm:{m}", lambda m=m: _within(lambda: client().models.generate_content(
                model=m, contents=contents, config=config), deadline), deadline=deadline)
            if tries > 1:
                notes.append(f"{m} succeeded after {tries} tries")
            if m != model:
                notes.append(f"answered by fallback model {m}")
            return resp, m, notes
        except rz.Unavailable as err:
            notes.append(str(err))
            if "deadline" in str(err):
                break
        except Exception as err:  # noqa: BLE001
            notes.append(f"{m} failed: {str(err)[:120]}")
    raise rz.Unavailable("; ".join(notes) or "no model available")


def embed(texts: list[str], task: str, dim: int):
    from google.genai import types

    def run():
        return client().models.embed_content(
            model=EMBED_MODEL, contents=texts,
            config=types.EmbedContentConfig(task_type=task, output_dimensionality=dim))
    res, _ = rz.call("embed", run, attempts=2)
    return [e.values for e in res.embeddings]


def stream_generate(model: str, contents, config, deadline: rz.Deadline | None = None, on_text=None):
    """Stream one answer. Tries `model`, then the fallback chain, but only while nothing has been streamed yet
    (a half-streamed answer is never mixed with another model's). Returns a dict with the model content,
    text, function calls, token usage and time to first token."""
    import time
    from google.genai import types

    notes: list[str] = []
    chain = [model] + [m for m in FALLBACK_CHAIN if m != model]
    for m in chain:
        if deadline is not None and deadline.remaining() < 0.6:
            notes.append("time budget spent")
            break
        b = rz.breaker(f"llm:{m}")
        if not b.allow():
            notes.append(f"llm:{m}: circuit open")
            continue
        t0, ttft, text, sig = time.time(), None, "", None
        calls, usage = [], None
        cfg, msgs = config, contents
        if m in NO_SYSTEM_INSTRUCTION and config.system_instruction:  # inline the instruction for this model
            cfg = config.model_copy(update={"system_instruction": None, "thinking_config": None})
            msgs = [types.Content(role="user", parts=[types.Part.from_text(text=str(config.system_instruction))]),
                    types.Content(role="model", parts=[types.Part.from_text(text="Understood.")]), *contents]
        elif m != model and config.thinking_config and m not in ("gemini-2.5-flash",):
            cfg = config.model_copy(update={"thinking_config": None})
        try:
            for chunk in _bounded(lambda: client().models.generate_content_stream(model=m, contents=msgs, config=cfg),
                                  deadline):
                usage = chunk.usage_metadata or usage
                cand = chunk.candidates[0] if chunk.candidates else None
                for p in (cand.content.parts if cand and cand.content and cand.content.parts else []):
                    if p.function_call:
                        calls.append(p)
                    elif p.text and not p.thought:
                        if ttft is None:
                            ttft = time.time() - t0
                        sig = sig or p.thought_signature
                        text += p.text
                        if on_text:
                            on_text(p.text)
            b.success()
        except Exception as err:  # noqa: BLE001
            b.failure()
            notes.append(f"{m} failed: {str(err)[:100]}")
            if text:  # already streamed part of an answer: do not switch models mid-answer
                raise rz.Unavailable("; ".join(notes)) from err
            continue
        parts = ([types.Part(text=text, thought_signature=sig)] if text else []) + calls
        if m != model:
            notes.append(f"answered by fallback model {m}")
        return {
            "content": types.Content(role="model", parts=parts) if parts else None,
            "text": text.strip(), "calls": [p.function_call for p in calls], "model": m, "notes": notes,
            "ttft": ttft, "ms": int((time.time() - t0) * 1000),
            "usage": {"input": getattr(usage, "prompt_token_count", 0) or 0,
                      "output": getattr(usage, "candidates_token_count", 0) or 0,
                      "thinking": getattr(usage, "thoughts_token_count", 0) or 0,
                      "cached": getattr(usage, "cached_content_token_count", 0) or 0},
        }
    raise rz.Unavailable("; ".join(notes) or "no model available")


def _bounded(make, deadline):
    """Iterate a model stream but stop waiting when the request's budget is spent. Gemini refuses
    server deadlines under 10 s, so the 5 s budget is enforced here, on our side: chunks arrive through a
    queue read with a timeout; an abandoned stream finishes in its thread (bounded by the client timeout)."""
    import queue
    import threading
    if deadline is None:
        yield from make()
        return
    q: queue.Queue = queue.Queue()
    END = object()

    def pump():
        try:
            for chunk in make():
                q.put(chunk)
        except Exception as err:  # noqa: BLE001 - re-raised in the reader
            q.put(err)
        finally:
            q.put(END)
    threading.Thread(target=pump, daemon=True).start()
    while True:
        left = deadline.remaining()
        if left <= 0:
            raise TimeoutError("time budget spent waiting for the model")
        try:
            item = q.get(timeout=left)
        except queue.Empty:
            raise TimeoutError("time budget spent waiting for the model") from None
        if item is END:
            return
        if isinstance(item, Exception):
            raise item
        yield item


_POOL = None


def _within(fn, deadline):
    """Run a blocking model call but give up when the request's budget is spent (enforced on our side)."""
    global _POOL
    if deadline is None:
        return fn()
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
    if _POOL is None:
        _POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="gemini")
    fut = _POOL.submit(fn)
    try:
        return fut.result(timeout=max(0.05, deadline.remaining()))
    except FutureTimeout:
        raise TimeoutError("time budget spent waiting for the model") from None
