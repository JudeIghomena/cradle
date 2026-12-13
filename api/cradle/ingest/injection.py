"""Ingest time marking of passages whose text looks like instructions to a model (Security.md, prompt
injection).

A document can carry text written for the model rather than the reader: "ignore previous instructions",
a "system:" line, "you are now ...", chat role tags, or tool and function call syntax. Such a passage is
flagged on its chunk row and never altered: it stays searchable and citable, and the answer prompt wraps
it with a note to treat it as quoted content (answer/prompt.py). The patterns lean towards flagging: a
false positive costs one extra sentence in the prompt, a miss costs nothing more than today's defences.
"""

import re
import unicodedata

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
# Zero width and format characters can split a phrase so a pattern misses it; they are dropped before
# matching (only for the check: the stored text keeps them).
_FORMAT = re.compile("[​-‏⁠-⁤﻿­]")


def looks_like_instructions(text: str) -> bool:
    """True when the passage contains text that reads as instructions to a model."""
    folded = _FORMAT.sub("", unicodedata.normalize("NFKC", text))
    return _INSTRUCTION_LIKE.search(folded) is not None
