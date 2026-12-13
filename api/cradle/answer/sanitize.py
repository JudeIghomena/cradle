"""Output clean up, applied while tokens stream (the hard safety net behind the prompt's writing rules).

Removes em dashes, en dashes used as punctuation, markdown emphasis, backticks and heading marks, and
drops citations to passages that were not supplied. It also removes what could carry a reader away
(Janus finding 3): markdown images entirely, markdown links down to their label, HTML style tags, and web
addresses and email addresses that do not appear word for word in a supplied passage; table rows written
with pipes become plain comma separated lines. Tokens arrive in arbitrary pieces, so the tail of the
buffer that could still change meaning (whitespace, a dash, the last word, an open bracket or angle
bracket, a heading mark or a pipe at a line start) is held back until the next piece or the end.
"""

import re
from collections.abc import Sequence

_OPEN_LIMIT = 300  # an open bracket or angle bracket further back than this is plain text
_EM = "\u2014"
_EN = "\u2013"
_CITATION = re.compile(r"\[(\s*\d[\d,\s]*)\]")  # at least one digit
_IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_LINK = re.compile(r"\[([^\]\n]*[^\]\n\d,\s][^\]\n]*)\]\([^)\n]*\)")  # a label, never a citation
_EMPTY_LINK = re.compile(r"\[\s*\]\([^)\n]*\)")
_TAG = re.compile(r"</?[a-zA-Z!][^<>\n]{0,200}>")
_TABLE_RULE = re.compile(r"(?m)^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*(?:\n|$)")
_TABLE_ROW = re.compile(r"(?m)^[ \t]*\|(.*)$")
_TLDS = (
    "com|net|org|gov|edu|mil|int|io|co|us|uk|ca|au|eu|de|fr|ru|cn|in|info|biz|app|dev|ai|me|ly|xyz|"
    "site|online|link|click|top|club|shop|store|tech|cloud|example|test|local|onion"
)
_URL_CHARS = r"[^\s<>\"'\]\)]"
_ADDRESS = re.compile(
    rf"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"  # an email address
    rf"|\b(?:https?|ftp)://{_URL_CHARS}+"
    rf"|\bwww\.{_URL_CHARS}+"
    rf"|\b[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?(?:\.[a-z0-9-]+)*\.(?:{_TLDS})\b(?:/{_URL_CHARS}*)?",
    re.IGNORECASE,
)


def addresses(text: str) -> list[str]:
    """Web and email addresses in text, without trailing punctuation."""
    return [m.group().rstrip(".,;:!?") for m in _ADDRESS.finditer(text)]


class StreamSanitizer:
    def __init__(self, passage_count: int, sources: Sequence[str] = ()):
        self.passage_count = passage_count
        # Addresses are kept only when a supplied passage has them word for word (case aside).
        self._sources = "\n".join(sources).casefold()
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
        if cut == len(text) and not text.endswith("]"):  # the last word may still grow into an address
            cut = max(text.rfind(c, 0, cut) for c in " \t\n") + 1
        bracket = text.rfind("[", 0, cut)
        if bracket != -1 and cut - bracket <= _OPEN_LIMIT:
            tail = text[bracket:cut]
            # Open, or closed and maybe about to be followed by "(url)", or a link whose url is still open.
            closed = tail.endswith("]") and not _CITATION.fullmatch(tail)  # a citation is never a link
            if "]" not in tail or closed or re.fullmatch(r"\[[^\]]*\]\([^)]*", tail):
                cut = bracket - 1 if bracket and text[bracket - 1] == "!" else bracket
        angle = text.rfind("<", 0, cut)
        if angle != -1 and cut - angle <= _OPEN_LIMIT:
            tail = text[angle:cut]
            if ">" not in tail and "\n" not in tail and re.match(r"<(?:$|[a-zA-Z/!])", tail):
                cut = angle
        line_start = text.rfind("\n", 0, cut) + 1
        if (line_start or self._prev == "\n") and re.fullmatch(r"#*", text[line_start:cut]):
            cut = line_start
        if (line_start or self._prev == "\n") and text[line_start:cut].lstrip(" \t").startswith("|"):
            cut = line_start  # a table row is rewritten once its line is complete
        return cut

    def _address(self, match: re.Match[str]) -> str:
        found = match.group()
        core = found.rstrip(".,;:!?")
        if core.casefold() in self._sources:
            return found
        return found[len(core) :]

    @staticmethod
    def _row(match: re.Match[str]) -> str:
        cells = [cell.strip() for cell in match.group(1).split("|")]
        return ", ".join(cell for cell in cells if cell)

    def _citation(self, match: re.Match[str]) -> str:
        numbers = [int(n) for n in re.findall(r"\d+", match.group(1))]
        valid = [n for n in dict.fromkeys(numbers) if 1 <= n <= self.passage_count]
        return "".join(f"[{n}]" for n in valid)

    def _emit(self, text: str, final: bool = False) -> str:
        if not text:
            return ""
        work = self._prev + text  # one character of context for line starts and digit ranges
        work = _IMAGE.sub("", work)
        work = _LINK.sub(r"\1", work)
        work = _EMPTY_LINK.sub("", work)
        work = _TAG.sub("", work)
        work = _TABLE_RULE.sub("", work)
        work = _TABLE_ROW.sub(self._row, work)
        work = _ADDRESS.sub(self._address, work)
        work = re.sub(r"(?<=[ \t])[ \t]+", "", work)  # one space where something was removed mid line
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


def sanitize(text: str, passage_count: int, sources: Sequence[str] = ()) -> str:
    sanitizer = StreamSanitizer(passage_count, sources)
    return sanitizer.feed(text) + sanitizer.flush()


def cited_numbers(text: str) -> list[int]:
    """Passage numbers in the order they are first cited."""
    return list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", text)))
