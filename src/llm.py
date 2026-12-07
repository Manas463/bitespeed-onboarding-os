"""
Gemini, with a disk cache.

The cache is keyed on the prompt alone. Re-running the same note costs
nothing and returns the same answer, which matters twice: a demo can be
rehearsed without paying for it, and a reviewer re-opening a proposal sees
what the first person saw rather than a fresh roll of the dice.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import time
from typing import Any

from google import genai
from google.genai import types

from .config import ROOT, load

CACHE = ROOT / ".cache"
CACHE.mkdir(exist_ok=True)

_client: genai.Client | None = None


def client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=load().gemini_api_key)
    return _client


def json_call(prompt: str, schema: dict, *, temperature: float = 0.0) -> Any:
    """Ask for structured JSON. Retries the free tier's intermittent 503s."""
    key = hashlib.sha256(prompt.encode()).hexdigest()[:40]
    cached = CACHE / f"{key}.json"
    if cached.exists():
        return json.loads(cached.read_text())

    cfg = types.GenerateContentConfig(
        temperature=temperature,
        response_mime_type="application/json",
        response_schema=schema,
    )

    last: Exception | None = None
    for attempt in range(4):
        try:
            r = client().models.generate_content(
                model=load().gemini_model, contents=prompt, config=cfg)
            data = json.loads(r.text)
            cached.write_text(json.dumps(data, indent=2))
            return data
        except Exception as exc:  # 503s on the free tier are routine
            last = exc
            if "503" not in str(exc) and "overloaded" not in str(exc).lower():
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError(f"Gemini unavailable after 4 attempts: {last}")


# ---------------------------------------------------------------- embeddings
def embed(texts: list[str], *, task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
    """
    Embed a batch, cached per text.

    `task` is not decoration. A document and a question about that document
    are embedded into the same space but with different intent, and saying
    which measurably improves recall. Everything stored is a DOCUMENT;
    everything typed into the chat box is a QUERY.
    """
    if not texts:
        return []
    s = load()
    out: list[list[float] | None] = []
    todo: list[tuple[int, str]] = []
    for i, t in enumerate(texts):
        key = hashlib.sha256(
            f"embed|{s.gemini_embed_model}|{s.embed_dim}|{task}|{t}".encode()).hexdigest()[:40]
        path = CACHE / f"{key}.json"
        if path.exists():
            out.append(json.loads(path.read_text()))
        else:
            out.append(None)
            todo.append((i, t))

    for i in range(0, len(todo), 50):
        window = todo[i:i + 50]
        for attempt in range(4):
            try:
                resp = client().models.embed_content(
                    model=s.gemini_embed_model,
                    contents=[t for _, t in window],
                    config=types.EmbedContentConfig(
                        task_type=task, output_dimensionality=s.embed_dim))
                break
            except Exception as exc:
                if attempt == 3 or ("503" not in str(exc)
                                    and "overloaded" not in str(exc).lower()):
                    raise
                time.sleep(2 ** attempt)
        for (idx, text), e in zip(window, resp.embeddings):
            out[idx] = list(e.values)
            key = hashlib.sha256(
                f"embed|{s.gemini_embed_model}|{s.embed_dim}|{task}|{text}".encode()
            ).hexdigest()[:40]
            (CACHE / f"{key}.json").write_text(json.dumps(out[idx]))
    return [v for v in out]  # type: ignore[misc]


def embed_one(text: str, *, task: str = "RETRIEVAL_QUERY") -> list[float]:
    return embed([text], task=task)[0]


def to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


def text_call(prompt: str, *, temperature: float = 0.1, files: list | None = None) -> str:
    """Plain prose back, for the answer itself. Not cached: the same question
    asked a week later should see a week's more evidence."""
    contents = ([*files, prompt] if files else prompt)
    r = client().models.generate_content(
        model=load().gemini_model, contents=contents,
        config=types.GenerateContentConfig(temperature=temperature))
    return (r.text or "").strip()


def upload(path):
    """Hand a file to Gemini for the audio and vision paths."""
    return client().files.upload(file=str(path))
