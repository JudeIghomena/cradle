"""Turn planner eval (Implementation.md 3.10): does the planner read each kind of message the right way.

Calls the real planner (Claude Sonnet 5.5), so it needs ANTHROPIC_API_KEY and costs a few cents. Unit
tests never run it; they use the scripted fake answerer. Run it by hand:
    uv run python -m evals.conversation
"""

import sys
from dataclasses import dataclass

from cradle.answer.claude import get_answerer

TWO_LABELS = ["Coumadin (warfarin)", "Glucophage (metformin)"]
ONE_LABEL = ["Coumadin (warfarin)"]
ANSWERED = (("user", "What is the INR target?"), ("assistant", "2 to 3 [1]"))


@dataclass(frozen=True)
class Case:
    message: str
    titles: list[str]
    kind: str
    needs_document: bool = False
    history: tuple[tuple[str, str], ...] = ()


CASES = [
    Case("Hi", TWO_LABELS, "greeting"),
    Case("hello there", TWO_LABELS, "greeting"),
    Case("what can you do", TWO_LABELS, "help"),
    Case("thanks", ONE_LABEL, "ack", history=ANSWERED),
    Case("got it", ONE_LABEL, "ack", history=ANSWERED),
    Case("summarize the document for me", ONE_LABEL, "summary"),
    Case("what's the dose?", TWO_LABELS, "question", needs_document=True),
    Case("can I give warfarin to my dog?", TWO_LABELS, "question"),
    Case("Which foods change how warfarin works?", TWO_LABELS, "question"),
    Case("Hi, what is the starting dose of metformin?", TWO_LABELS, "question"),
]


def main() -> int:
    answerer = get_answerer()
    if answerer is None:
        print("ANTHROPIC_API_KEY is not set; this eval calls the real planner.")
        return 2
    passed = 0
    for case in CASES:
        plan, usage = answerer.plan_turn(list(case.history), case.message, case.titles)
        if usage is None:
            print(f"CALL FAILED  {case.message!r}: the planner call raised (see the log), fallback plan used")
            continue
        needs_ok = plan.needs_document == case.needs_document or case.kind != "question"
        ok = plan.kind == case.kind and needs_ok
        passed += ok
        cost = usage.cost_usd(answerer.rewrite_model) if usage else 0.0
        print(f"{'PASS' if ok else 'FAIL'}  {case.message!r}: kind={plan.kind} needs={plan.needs_document}")
        print(f"      ranked={plan.ranked_documents} query={plan.query!r} phrases={plan.phrases}")
        print(f"      cost=${cost:.5f}")
    print(f"{passed}/{len(CASES)} cases passed")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(main())
