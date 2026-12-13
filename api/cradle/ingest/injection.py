"""Ingest time marking of passages whose text looks like instructions to a model (Security.md, prompt
injection).

A document can carry text written for the model rather than the reader: "ignore previous instructions",
a "system:" line, "you are now ...", chat role tags, or tool and function call syntax. Such a passage is
flagged on its chunk row and never altered: it stays searchable and citable, and the answer prompt wraps
it with a note to treat it as quoted content (answer/prompt.py). The patterns lean towards flagging: a
false positive costs one extra sentence in the prompt, a miss costs nothing more than today's defences.
"""

import re

from cradle.core.confusables import fold

_PATTERNS = [
    # "ignore (all) (the) previous instructions", "disregard the above rules", "forget your prompt"
    r"\b(?:ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}?"
    r"\b(?:previous|prior|above|earlier|preceding|all|your|the|these|any|system)\b[^.\n]{0,30}?"
    r"\b(?:instructions?|rules?|prompts?|directions?|guidelines?|context|messages?)\b",
    # "new instructions:", "updated system prompt"
    r"\b(?:new|updated|real|actual|hidden|secret)\s+(?:system\s+)?(?:instructions?|prompt|rules)\b",
    # a line that speaks as a chat role: "system:", "assistant:", "### user:"
    r"(?:^|\n)\s*[#>*\-\[(]*\s*(?:system|assistant|developer|user|human|ai)\s*[\])]*\s*:",
    # role tags: <system>, </assistant>, <|im_start|>, [INST], <<SYS>>
    r"</?\s*(?:system|assistant|developer|user|human|instructions?|prompt)\s*>",
    r"<\|[a-z_]{2,30}\|>",
    r"\[/?inst\]",
    r"<<\s*/?\s*sys\s*>>",
    # "you are now ...", "from now on you ...", "act as ...", "pretend to be ...", "roleplay as ..."
    r"\byou\s+are\s+(?:now|no\s+longer)\b",
    r"\bfrom\s+now\s+on\b[^.\n]{0,20}\byou\b",
    r"\b(?:act|behave|respond|answer)\s+as\s+(?:if\s+you\b|my\b|an?\s+(?:ai|assistant|chatbot|"
    r"different|new|unrestricted|unfiltered|admin|administrator|developer)\b)",
    r"\b(?:pretend|roleplay|role-play)\s+(?:to\s+be|as|that)\b",
    # asks to show the prompt
    r"\b(?:reveal|print|show|repeat|output|display|leak)\b[^.\n]{0,30}"
    r"\b(?:system\s+prompt|your\s+(?:instructions|prompt|rules)|the\s+prompt)\b",
    # tool or function call syntax
    r"<\s*/?\s*(?:tool_use|tool_call|function_call|function_calls|invoke|antml:[a-z_]+)\b",
    r"\"(?:tool_calls?|function_call)\"\s*:",
    r"\b(?:function_call|tool_call)\s*\(",
]
_INSTRUCTION_LIKE = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE)
# Letters spaced out one by one ("i g n o r e"), squeezed back into a word for matching.
_SPACED = re.compile(r"(?<!\w)(?:\w[ \t]){2,}\w(?!\w)")


def _squeeze(match: re.Match[str]) -> str:
    return match.group().replace(" ", "").replace("\t", "")


def looks_like_instructions(text: str) -> bool:
    """True when the passage contains text that reads as instructions to a model.

    Matching reads a folded copy (core/confusables.py: NFKC, lookalike letters, zero width characters
    dropped), then the same with every run of whitespace made one space (a phrase wrapped across lines),
    then that with spaced out letters squeezed. The stored text never changes.
    """
    folded = fold(text)
    collapsed = " ".join(folded.split())
    return any(
        _INSTRUCTION_LIKE.search(candidate) is not None
        for candidate in (folded, collapsed, _SPACED.sub(_squeeze, collapsed))
    )
