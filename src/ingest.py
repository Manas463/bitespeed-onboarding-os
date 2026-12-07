"""
Files in. Founder only.

Every modality converges on the same thing: a list of Passages, each one
carrying where in the file it came from. Nothing downstream knows whether the
evidence arrived as a call recording, a PDF or a pasted transcript - which is
what makes adding a modality one function rather than a second pipeline.

  .txt .md .srt .vtt   parsed here
  .docx                paragraphs and tables
  .pdf                 text layer; only pages with no text layer go to vision
  .csv .xlsx           rows, flattened
  audio                Gemini transcribes it natively - no separate STT
  images               Gemini describes them

A file is identified by the sha256 of its bytes, so uploading the same
recording twice is a no-op rather than a second set of proposals.
"""
from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
import pathlib
import re

from . import llm

AUDIO = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac", ".mp4"}
IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
TEXT = {".txt", ".md"}


@dataclasses.dataclass
class Passage:
    text: str
    speaker: str | None = None
    page: int | None = None
    ts_seconds: float | None = None

    def where(self, filename: str) -> str:
        if self.ts_seconds is not None:
            m, s = divmod(int(self.ts_seconds), 60)
            h, m = divmod(m, 60)
            at = f"{h:02d}:{m:02d}:{s:02d}"
            return f"{filename} @ {at}" + (f" ({self.speaker})" if self.speaker else "")
        if self.page is not None:
            return f"{filename} p.{self.page}"
        return filename


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------ parsers
_SRT_TIME = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
_SPEAKER = re.compile(r"^\s*([A-Z][\w.'\-]*(?:\s+[A-Z][\w.'\-]*){0,3})\s*:\s*(.*)$")


def parse_srt(text: str) -> list[Passage]:
    out: list[Passage] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip())
    for block in blocks:
        lines = [l for l in block.split("\n") if l.strip()]
        if lines and lines[0].strip().upper().startswith("WEBVTT"):
            lines = lines[1:]
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if not lines:
            continue
        start = None
        m = _SRT_TIME.search(lines[0])
        if m:
            h, mi, s, ms = m.group(1, 2, 3, 4)
            start = int(h) * 3600 + int(mi) * 60 + int(s) + int(ms) / 1000
            lines = lines[1:]
        body = " ".join(lines).strip()
        if not body:
            continue
        speaker = None
        sm = _SPEAKER.match(body)
        if sm:
            speaker, body = sm.group(1), sm.group(2)
        out.append(Passage(text=body, speaker=speaker, ts_seconds=start))
    return out


def parse_txt(text: str) -> list[Passage]:
    return [Passage(text=p.strip())
            for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def parse_docx(path: pathlib.Path) -> list[Passage]:
    import docx
    d = docx.Document(str(path))
    out = [Passage(text=p.text.strip()) for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        rows = [" | ".join(c.text.strip() for c in r.cells) for r in t.rows]
        rows = [r for r in rows if r.replace("|", "").strip()]
        if rows:
            out.append(Passage(text="\n".join(rows)))
    return out


def parse_pdf(path: pathlib.Path) -> list[Passage]:
    """Text layer where there is one; vision only for the pages without."""
    import pymupdf
    out: list[Passage] = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc, start=1):
            text = page.get_text().strip()
            if text:
                out.append(Passage(text=text, page=i))
            else:
                # A scanned page. This is the only part that costs a call,
                # and only the pages that need it pay.
                pix = page.get_pixmap(dpi=150)
                tmp = path.with_suffix(f".p{i}.png")
                pix.save(tmp)
                try:
                    said = llm.text_call(IMAGE_PROMPT, files=[llm.upload(tmp)])
                    if said:
                        out.append(Passage(text=said, page=i))
                finally:
                    tmp.unlink(missing_ok=True)
    return out


def parse_table(path: pathlib.Path) -> list[Passage]:
    if path.suffix.lower() == ".csv":
        rows = list(csv.reader(io.StringIO(
            path.read_text(encoding="utf-8", errors="replace"))))
        body = "\n".join(" | ".join(r) for r in rows if any(c.strip() for c in r))
        return [Passage(text=body)] if body else []
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = [" | ".join("" if c is None else str(c) for c in r)
                for r in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if r.replace("|", "").strip()]
        if rows:
            out.append(Passage(text=f"Sheet '{ws.title}':\n" + "\n".join(rows)))
    return out


# ------------------------------------------------------------------ gemini
TRANSCRIBE_PROMPT = """\
Transcribe this recording as plain text, one line per speaker turn, in the
form "MM:SS Speaker: what they said".

Only name a speaker when the audio makes the identity clear - someone
introduces themselves, or is addressed by name. Otherwise write "Speaker 1",
"Speaker 2". Never invent a name for a voice, and never assign one because
the topic belongs to that person. An unidentified speaker is a correct
answer; a guessed one is not.

Transcribe what was actually said, including corrections. "Rohan owns that,
no wait, that's mine" must survive verbatim - who owns the work depends on it.
{roster}"""

IMAGE_PROMPT = """\
Describe this image as structured text.
- Transcribe ALL visible text exactly.
- Render any table or board as rows of "col | col | col".
- State numeric values exactly as shown, with their labels.
- Do not speculate about anything not visible."""

_LINE = re.compile(r"^\s*(?:(\d{1,2}):(\d{2})(?::(\d{2}))?\s+)?([^:]{1,40}?):\s*(.*)$")


def transcribe(path: pathlib.Path, roster: list[str] | None = None) -> list[Passage]:
    block = ""
    if roster:
        # Spelling help and a closed set, NOT permission to assign names.
        # Without it a correctly-heard name comes back misspelled and then
        # fails to resolve to a person, which silently loses the owner.
        block = ("\nPeople who may be in this call (use these exact spellings, "
                 "and only when the audio identifies someone):\n"
                 + "\n".join(f"  - {r}" for r in roster))
    said = llm.text_call(TRANSCRIBE_PROMPT.format(roster=block),
                         files=[llm.upload(path)], temperature=0.0)
    out: list[Passage] = []
    for line in said.split("\n"):
        if not line.strip():
            continue
        m = _LINE.match(line)
        if m:
            a, b, c, who, what = m.groups()
            ts = None
            if a is not None:
                ts = (int(a) * 3600 + int(b) * 60 + int(c)) if c else (int(a) * 60 + int(b))
            out.append(Passage(text=what.strip(), speaker=who.strip(), ts_seconds=ts))
        else:
            out.append(Passage(text=line.strip()))
    return out


# ------------------------------------------------------------------ router
def load_file(path: pathlib.Path, roster: list[str] | None = None) -> tuple[str, list[Passage]]:
    ext = path.suffix.lower()
    if ext in {".srt", ".vtt"}:
        return "transcript", parse_srt(path.read_text(encoding="utf-8", errors="replace"))
    if ext in TEXT:
        return "text", parse_txt(path.read_text(encoding="utf-8", errors="replace"))
    if ext == ".docx":
        return "docx", parse_docx(path)
    if ext == ".pdf":
        return "pdf", parse_pdf(path)
    if ext in {".csv", ".xlsx"}:
        return "table", parse_table(path)
    if ext in AUDIO:
        return "audio", transcribe(path, roster)
    if ext in IMAGE:
        said = llm.text_call(IMAGE_PROMPT, files=[llm.upload(path)], temperature=0.0)
        return "image", ([Passage(text=said)] if said else [])
    raise ValueError(
        f"{ext or 'that'} is not a file type this reads. "
        f"Try audio, .pdf, .docx, .txt, .srt, .csv or an image.")


def group(passages: list[Passage], target_chars: int = 1200) -> list[list[Passage]]:
    """Group on speaker turns and paragraphs, never mid-turn."""
    out: list[list[Passage]] = []
    cur: list[Passage] = []
    size = 0
    for p in passages:
        if cur and size + len(p.text) > target_chars:
            out.append(cur)
            cur, size = [], 0
        cur.append(p)
        size += len(p.text)
    if cur:
        out.append(cur)
    return out


def render(g: list[Passage]) -> str:
    return "\n".join((f"{p.speaker}: " if p.speaker else "") + p.text for p in g)
