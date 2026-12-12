"""Output clean up, applied while tokens stream (the hard safety net behind the prompt's writing rules).

Removes em dashes, en dashes used as punctuation, markdown emphasis, backticks and heading marks, and
drops citations to passages that were not supplied. Tokens arrive in arbitrary pieces, so the tail of the
buffer that could still change meaning (whitespace, a dash, an open bracket, a heading mark at a line
start) is held back until the next piece or the end.
"""

import re

_OPEN_CITATION_LIMIT = 16
_EM = "\u2014"
_EN = "\u2013"
_CITATION = re.compile(r"\[(\s*\d[\d,\s]*)\]")  # at least one digit


class StreamSanitizer:
    def __init__(self, passage_count: int):
        self.passage_count = passage_count
        self._pending = ""
        self._prev = "\n"  # last character already emitted; start of text behaves like a line start

    def feed(self, chunk: str) -> str:
        self._pending += chunk
        cut = self._safe_cut(self._pending)
        ready, self._pending = self._pending[:cut], self._pending[cut:]
        return self._emit(ready)

    def flush(self) -> str:
        ready, self._pending = self._pending, ""
        return self._emit(ready, final=True)

    def _safe_cut(self, text: str) -> int:
        cut = len(text.rstrip(" \t\r\n" + _EM + _EN))  # spaces and dashes may still pair up
        bracket = text.rfind("[", 0, cut)
        if bracket != -1 and "]" not in text[bracket:cut] and cut - bracket <= _OPEN_CITATION_LIMIT:
            cut = bracket
        line_start = text.rfind("\n", 0, cut) + 1
        if (line_start or self._prev == "\n") and re.fullmatch(r"#*", text[line_start:cut]):
            cut = line_start
        return cut

    def _citation(self, match: re.Match[str]) -> str:
        numbers = [int(n) for n in re.findall(r"\d+", match.group(1))]
        valid = [n for n in dict.fromkeys(numbers) if 1 <= n <= self.passage_count]
        return "".join(f"[{n}]" for n in valid)

    def _emit(self, text: str, final: bool = False) -> str:
        if not text:
            return ""
        work = self._prev + text  # one character of context for line starts and digit ranges
        work = re.sub(rf"(?<=\d){_EN}(?=\d)", "-", work)
        work = re.sub(rf"[ \t]*[{_EM}{_EN}][ \t]*", ", ", work)  # never across a newline
        work = re.sub(r",\s*,", ",", work)
        work = re.sub(r"(?<=\n), ", "", work)
        work = work.replace("*", "").replace("`", "")
        work = re.sub(r"(?<=\n)#+[ \t]*", "", work)
        work = _CITATION.sub(self._citation, work)
        out = work[1:]
        if final:
            out = out.rstrip(", ") if out.endswith(", ") else out
        if out:
            self._prev = out[-1]
        return out


def sanitize(text: str, passage_count: int) -> str:
    sanitizer = StreamSanitizer(passage_count)
    return sanitizer.feed(text) + sanitizer.flush()


def cited_numbers(text: str) -> list[int]:
    """Passage numbers in the order they are first cited."""
    return list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", text)))
