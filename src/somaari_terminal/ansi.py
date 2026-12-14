"""Incremental ANSI escape parser for the output view.

Keeps a small SGR subset (reset, bold, 16 foreground colours) and turns everything else
(cursor movement, OSC titles, backgrounds, 24-bit colour, …) into nothing. A lone carriage
return becomes a CarriageReturn token so the view can redraw progress lines in place.
Escapes and `\\r\\n` pairs split across chunks are held until the next feed().
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Text:
    text: str
    fg: int | None = None  # 0–15 (8–15 = bright), None = the stream's default colour
    bold: bool = False


@dataclass(frozen=True, slots=True)
class CarriageReturn:
    pass


Token = Text | CarriageReturn

# CSI (ESC [ params final), OSC (ESC ] … BEL or ST), other two/three-byte escapes.
_ESCAPE_RE = re.compile(
    r"""
    \x1b\[(?P<csi>[0-?]*)[ -/]*(?P<final>[@-~])
    | \x1b\][^\x07\x1b]*(?:\x07|\x1b\\)
    | \x1b[()*+][0-~]
    | \x1b[ -/]*[0-~]
    """,
    re.VERBOSE,
)
# Control characters dropped from text (keeps \t and \n; \r and ESC are handled separately).
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1a\x1c-\x1f\x7f]")
# An escape that may still be incomplete at the end of a chunk.
_PARTIAL_ESC_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[()*+]|[ -/]*)?\Z")


class AnsiParser:
    def __init__(self) -> None:
        self.fg: int | None = None
        self.bold = False
        self._pending = ""

    def reset(self) -> None:
        self.fg, self.bold, self._pending = None, False, ""

    def _hold_back(self, data: str) -> str:
        """Hold back a trailing partial escape or trailing \\r for the next feed()."""
        esc_idx = data.rfind("\x1b")
        if esc_idx >= 0:
            # An incomplete OSC ending in ESC (e.g. `\\x1b]title\\x1b`) starts at the previous ESC.
            if esc_idx == len(data) - 1 and esc_idx > 0:
                prev = data.rfind("\x1b", 0, esc_idx)
                if prev >= 0:
                    esc_idx = prev
            m = _PARTIAL_ESC_RE.search(data, esc_idx)
            if m:
                self._pending = data[m.start() :]
                return data[: m.start()]
        if data.endswith("\r"):
            self._pending = "\r"
            return data[:-1]
        return data

    def feed(self, chunk: str) -> list[Token]:
        data = self._pending + chunk if self._pending else chunk
        self._pending = ""
        if not data:
            return []
        if "\x1b" not in data:
            if data.endswith("\r"):
                data, self._pending = data[:-1], "\r"
            tokens: list[Token] = []
            self._text(data, tokens)
            return tokens

        data = self._hold_back(data)
        tokens = []
        if "\x1b" not in data:
            self._text(data, tokens)
            return tokens

        pos = 0
        for esc in _ESCAPE_RE.finditer(data):
            self._text(data[pos : esc.start()], tokens)
            if esc.group("final") == "m":
                self._sgr(esc.group("csi"))
            pos = esc.end()
        self._text(data[pos:], tokens)
        return tokens

    def feed_plain(self, chunk: str) -> list[str]:
        """Strip ANSI escapes and controls; returns segments separated by lone \\r."""
        data = self._pending + chunk if self._pending else chunk
        self._pending = ""
        if not data:
            return []
        data = self._hold_back(data)
        if not data:
            return []
        if "\r\n" in data:
            data = data.replace("\r\n", "\n")
        if "\x1b" in data:
            data = _ESCAPE_RE.sub("", data)
            if "\x1b" in data:
                data = data.replace("\x1b", "")
        data = _CONTROL_RE.sub("", data)
        if "\r" in data:
            return data.split("\r")
        return [data] if data else []

    def flush(self) -> list[Token]:
        """End of stream: emit whatever is held back (a lone \\r)."""
        pending, self._pending = self._pending, ""
        return [CarriageReturn()] if pending == "\r" else []

    def _text(self, text: str, tokens: list[Token]) -> None:
        if not text:
            return
        if "\r" in text:
            text = text.replace("\r\n", "\n")
        if "\x1b" in text:
            text = text.replace("\x1b", "")
        text = _CONTROL_RE.sub("", text)
        if "\r" not in text:
            if text:
                tokens.append(Text(text, self.fg, self.bold))
            return
        for i, part in enumerate(text.split("\r")):
            if i:
                tokens.append(CarriageReturn())
            if part:
                tokens.append(Text(part, self.fg, self.bold))

    def _sgr(self, params: str) -> None:
        if not params or params == "0":
            self.fg, self.bold = None, False
            return
        if params == "1":
            self.bold = True
            return
        if params == "22":
            self.bold = False
            return
        if ";" not in params and ":" not in params and params.isdigit():
            code = int(params)
            if 30 <= code <= 37:
                self.fg = code - 30
            elif 90 <= code <= 97:
                self.fg = code - 90 + 8
            elif code == 39:
                self.fg = None
            return
        if ":" in params:
            params = params.replace(":", ";")
        codes = [int(p) if p.isdigit() else 0 for p in params.split(";")]
        i = 0
        while i < len(codes):
            code = codes[i]
            if code == 0:
                self.fg, self.bold = None, False
            elif code == 1:
                self.bold = True
            elif code == 22:
                self.bold = False
            elif 30 <= code <= 37:
                self.fg = code - 30
            elif 90 <= code <= 97:
                self.fg = code - 90 + 8
            elif code == 39:
                self.fg = None
            elif code in (38, 48):
                # Extended colour: 5;n (256-colour) or 2;r;g;b (24-bit).
                mode = codes[i + 1] if i + 1 < len(codes) else None
                if mode == 5:
                    n = codes[i + 2] if i + 2 < len(codes) else 0
                    if code == 38:
                        self.fg = n if n < 16 else None
                    i += 2
                elif mode == 2:
                    if code == 38:
                        self.fg = None
                    i += 4
                else:
                    i += 1
            i += 1
