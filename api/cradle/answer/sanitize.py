"""Output clean up, applied while tokens stream (the hard safety net behind the prompt's writing rules).

Removes em dashes, en dashes used as punctuation, markdown emphasis, backticks and heading marks, and
drops citations to passages that were not supplied. It also removes what could carry a reader away
(Janus finding 3): markdown images entirely, markdown links down to their label (any scheme), real HTML
tags (a known tag name, a closing tag, or a chat role tag; a comparison such as "ALT <ULN and >2" stays),
and web and email addresses that do not appear in a supplied passage; table rows written with pipes become
plain comma separated lines.

Addresses are found in a folded copy of the text (core/confusables.py: NFKC, lower case, Cyrillic and Greek
lookalikes, ideographic and fullwidth dots, zero width characters), with obfuscations undone ("[.]", "(.)",
" dot ", "hxxp", a domain split across a line break), and any label.label ending in a letter only top
level domain of 2 to 24 letters counts, so no fixed list of domains can be dodged. A passage allows an
address only when it has it after the same folding. Tokens arrive in arbitrary pieces, so the tail of the
buffer that could still change meaning (whitespace, a dash, the last word, an open bracket or angle
bracket, a heading mark or a pipe at a line start) is held back until the next piece or the end.
"""

import re
from collections.abc import Callable, Sequence

from cradle.core.confusables import fold_with_map

_OPEN_LIMIT = 300  # an open bracket or angle bracket further back than this is plain text
_EM = "\u2014"
_EN = "\u2013"
_CITATION = re.compile(r"\[(\s*\d[\d,\s]*)\]")  # at least one digit
_TARGET = r"\((?:[^()\n]|\([^()\n]*\))*\)"  # a link target, one level of parentheses inside allowed
_IMAGE = re.compile(rf"!\[[^\]\n]*\]{_TARGET}")
_LINK = re.compile(rf"\[([^\]\n]*[^\]\n\d,\s][^\]\n]*)\]{_TARGET}")  # a label, never a citation
_EMPTY_LINK = re.compile(rf"\[\s*\]{_TARGET}")
_TAG_NAMES = (
    "a|abbr|address|area|article|aside|audio|b|base|bdi|bdo|big|blink|blockquote|body|br|button|canvas|"
    "caption|center|cite|code|col|colgroup|data|dd|del|details|dfn|dialog|div|dl|dt|em|embed|fieldset|"
    "figcaption|figure|font|footer|form|frame|frameset|h[1-6]|head|header|hr|html|i|iframe|img|input|ins|"
    "kbd|label|legend|li|link|main|map|mark|marquee|math|menu|meta|meter|nav|noscript|object|ol|optgroup|"
    "option|output|p|param|picture|pre|progress|q|s|samp|script|section|select|small|source|span|strike|"
    "strong|style|sub|summary|sup|svg|table|tbody|td|template|textarea|tfoot|th|thead|time|title|tr|track|"
    "tt|u|ul|var|video|wbr|xmp|"
    "system|assistant|user|human|developer|instructions?|prompt|question|passages?|note|name|"
    "tool_use|tool_call|function_calls?|invoke|parameter"
)
_TAG = re.compile(
    rf"<(?:/?(?:{_TAG_NAMES})(?=[\s/>])[^<>\n]{{0,200}}|/[a-zA-Z][\w:-]{{0,40}}\s*|!--[^<>\n]{{0,200}}--|"
    rf"\|[a-zA-Z_]{{2,30}}\|)>",
    re.IGNORECASE,
)
_TABLE_RULE = re.compile(r"(?m)^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*(?:\n|$)")
_TABLE_ROW = re.compile(r"(?m)^[ \t]*\|(.*)$")
_URL_CHARS = r"[^\s<>\"'\]\)]"
# Matched against folded text (lower case, plain dots), so every pattern is lower case.
_ADDRESS = re.compile(
    rf"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"  # an email address
    rf"|\b(?:https?|ftp|javascript|data|file):/*{_URL_CHARS}+"
    rf"|\bwww\.{_URL_CHARS}+"
    # any label.label ending in a letter only top level domain of 2 to 24 letters
    rf"|(?<![\w.-])[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?(?:\.[a-z0-9-]{{1,63}})*\.[a-z]{{2,24}}"
    rf"(?![\w-])(?:/{_URL_CHARS}*)?"
)
_OBFUSCATED: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"hxxp"), "http"),
    (re.compile(r"\s*(?:\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\)|\{dot\})\s*"), "."),
    (re.compile(r"(?<=[a-z0-9])[ \t]+dot[ \t]+(?=[a-z0-9])"), "."),
]
# A domain split across a line break: "evil.\ncom" or "evil\n.com" (the second part must be lower case in
# the original, so a sentence ending a line before a capitalised one is never joined).
_SPLIT = re.compile(r"(?<=[a-z0-9])(?:\.[ \t]*\n\s*|[ \t]*\n\s*\.)(?=[a-z]{2,24}(?![a-z]))")


def _replace(
    folded: str, origins: list[int], pattern: re.Pattern[str], repl: str, keep: Callable[[int], bool]
) -> tuple[str, list[int]]:
    chars: list[str] = []
    mapped: list[int] = []
    last = 0
    for m in pattern.finditer(folded):
        if not keep(m.end()):
            continue
        chars.append(folded[last : m.start()])
        mapped.extend(origins[last : m.start()])
        chars.append(repl)
        mapped.extend([origins[m.start()]] * len(repl))
        last = m.end()
    chars.append(folded[last:])
    mapped.extend(origins[last:])
    return "".join(chars), mapped


def _prepared(text: str) -> tuple[str, list[int]]:
    """Folded text with obfuscated addresses undone, and the original index of each character."""
    folded, origins = fold_with_map(text)
    for pattern, repl in _OBFUSCATED:
        folded, origins = _replace(folded, origins, pattern, repl, lambda _: True)

    def lower_in_original(at: int) -> bool:
        return at < len(origins) - 1 and text[origins[at]].islower()

    return _replace(folded, origins, _SPLIT, ".", lower_in_original)


def address_spans(text: str) -> list[tuple[int, int, str]]:
    """(start, end, folded address) for each address in text, end before any trailing punctuation."""
    folded, origins = _prepared(text)
    spans = []
    for m in _ADDRESS.finditer(folded):
        core = m.group().rstrip(".,;:!?")
        if core:
            spans.append((origins[m.start()], origins[m.start() + len(core)], core))
    return spans


def addresses(text: str) -> list[str]:
    """Web and email addresses in text (folded), without trailing punctuation."""
    return [core for _, _, core in address_spans(text)]


def folded_sources(sources: Sequence[str]) -> str:
    return _prepared("\n".join(sources))[0]


def strip_addresses(text: str, sources: Sequence[str] = (), *, folded: str | None = None) -> str:
    """text without the addresses no source has (after the same folding)."""
    allowed = folded if folded is not None else folded_sources(sources)
    removed = False
    for start, end, core in reversed(address_spans(text)):
        if core not in allowed:
            text, removed = text[:start] + text[end:], True
    return re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", text) if removed else text


_HOLD = re.compile(r"(?:^|(?<=\s))(\S+(?:[ \t]+dot|[ \t]*[\[({]\.?[\])}]?|\.))$", re.IGNORECASE)


class StreamSanitizer:
    def __init__(self, passage_count: int, sources: Sequence[str] = ()):
        self.passage_count = passage_count
        # Addresses are kept only when a supplied passage has them (after the same folding).
        self._sources = folded_sources(sources)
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
            if "]" not in tail or closed or re.fullmatch(r"\[[^\]]*\]\((?:[^()]|\([^()]*\))*\(?[^()]*", tail):
                cut = bracket - 1 if bracket and text[bracket - 1] == "!" else bracket
        angle = text.rfind("<", 0, cut)
        if angle != -1 and cut - angle <= _OPEN_LIMIT:
            tail = text[angle:cut]
            if ">" not in tail and "\n" not in tail and re.match(r"<(?:$|[a-zA-Z/!])", tail):
                cut = angle
        held = _HOLD.search(text, 0, cut)  # "evil dot", "evil [.]" or "evil." may still become an address
        if held:
            cut = held.start(1)
        line_start = text.rfind("\n", 0, cut) + 1
        if (line_start or self._prev == "\n") and re.fullmatch(r"#*", text[line_start:cut]):
            cut = line_start
        if (line_start or self._prev == "\n") and text[line_start:cut].lstrip(" \t").startswith("|"):
            cut = line_start  # a table row is rewritten once its line is complete
        return cut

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
        work = strip_addresses(work, folded=self._sources)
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


_SENTENCE = re.compile(r"(?<=[.!?])[ \t]+")
# A run of list separators with nothing between them, left where invalid citations were removed.
_SEPARATORS = re.compile(r"(?:[ \t]*(?:,|\b(?:or|and)\b))+[ \t]*", re.IGNORECASE)
_KEPT_CITATION = re.compile(r"\[\d+\]")


def _residue(run: str, after: str) -> bool:
    """A separator run no normal sentence has: a space before a comma, two commas back to back, or a separator
    right before the end of the sentence. "and, if needed," is a normal sentence and stays."""
    if "," not in run and not re.match(r"[ \t]*[.;:!?]?[ \t]*$", after):
        return False
    return bool(
        re.search(r"[ \t],", run) or re.search(r",[ \t]*,", run) or re.match(r"[ \t]*[.;:!?]?[ \t]*$", after)
    )


def _tidy_sentence(sentence: str) -> str | None:
    """The sentence without citation residue, or None when it only talked about removed citations.
    A loop, not recursion: a model told to repeat a removed citation many times must not crash the answer."""
    while True:
        for m in _SEPARATORS.finditer(sentence):
            if _residue(m.group(), sentence[m.end() :]):
                break
        else:
            return sentence
        kept = list(_KEPT_CITATION.finditer(sentence))
        if not kept:
            return None
        if m.start() >= kept[-1].end():
            # The residue follows the last real citation: the sentence ends there.
            end = re.search(r"[.!?]?$", sentence.rstrip())
            stop = end.group() if end else ""
            return sentence[: kept[-1].end()].rstrip(" ,;:") + (stop or ".")
        cut = sentence[: m.start()] + " " + sentence[m.end() :]
        sentence = re.sub(r"[ \t]{2,}", " ", cut).strip()


def drop_citation_residue(text: str) -> str:
    """text without what removed citations leave behind: a sentence that only listed them is dropped, and
    in a sentence that still cites a passage the dangling list is cut out."""
    title, sep, rest = text.partition("\n")
    if not sep:
        return text
    lines = [title]  # The title line was checked by title_backed() and carries no citation: kept as is.
    for line in rest.split("\n"):
        point = line.startswith("- ")
        body = line[2:] if point else line
        kept = [t for t in (_tidy_sentence(s) for s in _SENTENCE.split(body)) if t]
        tidy = " ".join(kept)
        if body.strip() and not tidy:
            continue
        lines.append(("- " + tidy) if point else tidy)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def cited_numbers(text: str) -> list[int]:
    """Passage numbers in the order they are first cited."""
    return list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", text)))
