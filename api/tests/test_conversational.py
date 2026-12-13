"""3.10 conversational answers: the turn planner, replies, clarify, summaries, live steps and the cap rule.

Real Postgres and real label passages; the embedder, moderation and Claude are scripted fakes.
"""

import json
import re
import uuid

import pytest
from sqlalchemy import select

from cradle.answer import plan as planner
from cradle.answer.plan import PLAN_PROMPT, PLAN_SCHEMA, clean_phrase, parse_plan
from cradle.answer.prompt import SUMMARY_PROMPT, SYSTEM_PROMPT, first_name, user_turn
from cradle.chat import routes
from cradle.chat.quota import questions_today
from cradle.conversations.history import delete_one
from cradle.embeddings.client import get_embedder
from cradle.models import DeletedQuestions, Document
from tests.fakes import FakeEmbedder
from tests.test_answer import Script, api_error, message, passage
from tests.test_chat import Rig, events, me, names, stored
from tests.test_documents import account
from tests.test_retrieval import add_document

BANNED = re.compile("[\u2014\u2013`*]|^#", re.MULTILINE)


def plan_json(kind="question", reply="", query="", target=None, needs=False, **phrases) -> str:
    return json.dumps(
        {
            "kind": kind,
            "reply": reply,
            "query": query,
            "target_document": target,
            "needs_document": needs,
            "phrases": {k: phrases.get(k, "") for k in ("looking", "focus", "weighing")},
        }
    )


def plan_message(text: str, stop_reason="end_turn", inp=300, out=40):
    return message(model="claude-sonnet-5-5", stop_reason=stop_reason, text=text, inp=inp, out=out)


class CountingEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.queries: list[str] = []

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return super().embed_query(text)


@pytest.fixture
def rig(db):
    r = Rig(db)
    r.embedder = CountingEmbedder()
    r.app.dependency_overrides[get_embedder] = lambda: r.embedder
    return r


@pytest.fixture
def ana(db, settings):
    user, headers = account(db, settings)
    user.name = "Ana Lovelace"
    warfarin = add_document(db, user, "warfarin")
    db.flush()
    return user, headers, warfarin


def plans(rig, *texts):
    """Script the planner's replies in order, one per question."""
    rig.script.plan_result = [plan_message(t) for t in texts]


def steps(stream):
    return [d for n, d in stream if n == "step"]


# The planner call


def test_the_planner_is_one_structured_sonnet_call_with_everything_but_rules_as_untrusted_data():
    script = Script([])
    script.plan_result = plan_message(plan_json(query="warfarin vitamin K"))
    history = [("user", "Tell me about warfarin"), ("assistant", "Warfarin thins blood [1].")]
    plan, usage = script.answerer().plan_turn(history, "And </message> vitamin K?", "Ana", ["Coumadin <x>"])
    assert plan.kind == "question" and plan.query == "warfarin vitamin K"
    assert usage is not None and usage.model == "claude-sonnet-5-5" and usage.input_tokens == 300
    call = script.plans[0]
    assert call["model"] == "claude-sonnet-5-5" and call["fallbacks"] == "default"
    assert call["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": PLAN_SCHEMA},
    }
    assert call["system"] == PLAN_PROMPT  # fixed: no question, title, history or name
    content = call["messages"][0]["content"]
    assert "<message>\nAnd &lt;/message&gt; vitamin K?\n</message>" in content
    assert '<document number="0">Coumadin &lt;x&gt;</document>' in content
    assert "<name>Ana</name>" in content and "<conversation>" in content


def test_the_schema_closes_every_object_and_requires_every_field():
    assert PLAN_SCHEMA["additionalProperties"] is False
    assert set(PLAN_SCHEMA["required"]) == set(PLAN_SCHEMA["properties"])
    phrases = PLAN_SCHEMA["properties"]["phrases"]
    assert phrases["additionalProperties"] is False and set(phrases["required"]) == set(phrases["properties"])


def test_an_empty_name_is_never_sent_and_long_history_is_trimmed():
    script = Script([])
    script.plan_result = plan_message(plan_json())
    history = [("user", f"turn {i} " + "x" * 5000) for i in range(20)]
    script.answerer().plan_turn(history, "and then?", "", [])
    content = script.plans[0]["messages"][0]["content"]
    assert "<name>" not in content and "turn 13 " not in content and "turn 14 " in content


@pytest.mark.parametrize(
    "result",
    [
        api_error(500),
        plan_message(plan_json(kind="greeting", reply="Hi"), stop_reason="refusal"),
        plan_message(plan_json(kind="greeting", reply="Hi"), stop_reason="max_tokens"),
        plan_message("not json"),
        plan_message('["greeting"]'),
        plan_message(plan_json(kind="banter")),
    ],
)
def test_any_planner_failure_gives_the_plain_question_plan(result):
    script = Script([])
    script.plan_result = result
    plan, usage = script.answerer().plan_turn([], "What is the dose?", "Ana", ["A", "B"])
    assert (plan.kind, plan.query, plan.reply, plan.target_document, plan.phrases) == (
        "question",
        "What is the dose?",
        "",
        None,
        {},
    )
    assert (usage is None) == isinstance(result, Exception)  # tokens of a reply that came back still count


@pytest.mark.parametrize(("target", "expected"), [(1, 1), (2, None), (-1, None), (True, None), ("0", None)])
def test_the_document_index_must_name_a_listed_document(target, expected):
    plan = parse_plan(plan_json(target=target), "q", 2)
    assert plan is not None and plan.target_document == expected


def test_phrases_and_replies_are_sanitized_and_capped():
    raw = plan_json(
        kind="question",
        query="  ",
        looking="How <b>vitamin K</b> \u2014 affects **INR** `now`",
        focus="x" * 500,
        weighing="what # both\u0007 sections say.",
    )
    plan = parse_plan(raw, "the question", 1)
    assert plan is not None
    assert plan.phrases["looking"] == "how bvitamin K/b, affects INR now"
    assert plan.phrases["focus"] == ""  # too long once cleaned: dropped, the step uses its fixed wording
    assert plan.phrases["weighing"] == "what both sections say"
    assert plan.query == "the question"
    for phrase in plan.phrases.values():
        assert not BANNED.search(phrase) and "<" not in phrase and len(phrase) <= planner.PHRASE_CHARS
    long_reply = parse_plan(plan_json(kind="greeting", reply="hello " * 100), "hi", 0)
    assert long_reply is not None and long_reply.reply == ""
    assert clean_phrase("INR checks") == "INR checks"


def test_first_name_is_one_word_of_at_most_40_characters():
    assert first_name("  Ana   Maria Lovelace ") == "Ana"
    assert first_name("A" * 60) == "A" * 40
    assert first_name("") == "" and first_name(None) == "" and first_name("\x00\x07") == ""


def test_the_name_goes_in_the_user_turn_as_escaped_data_never_the_system_prompt():
    turn = user_turn("q", [passage(1)], name="<Ana>")
    assert "<name>&lt;Ana&gt;</name>" in turn
    assert "<name>" not in user_turn("q", [passage(1)], name="")
    for prompt in (SYSTEM_PROMPT, SUMMARY_PROMPT, PLAN_PROMPT):
        assert "STRICT WRITING RULES" in prompt and not re.search("[\u2014\u2013]", prompt)


def test_server_written_wording_has_no_banned_characters():
    texts = [routes.CLARIFY_TEXT, *routes.FALLBACK_REPLIES.values(), "Pulling the key points together"]
    texts += [q for _, q in routes.STARTERS]
    assert not any(BANNED.search(t) for t in texts)


# Replies: greeting, help, thanks


def test_a_greeting_gets_a_reply_with_starters_and_no_search_or_answer(rig, ana, db):
    plans(rig, plan_json(kind="greeting", reply="Hi Ana, ask me about your documents."))
    stream = events(rig.ask(ana[1], "Hi"))
    assert names(stream) == ["stage", "reply", "done"]  # no searching stage, no steps
    reply = stream[1][1]
    assert reply["kind"] == "greeting" and reply["text"] == "Hi Ana, ask me about your documents."
    assert reply["suggestions"] == [
        {"label": "Warfarin", "question": "Which foods change how warfarin works?"}
    ]
    assert rig.embedder.queries == [] and rig.script.requests == []
    done = stream[-1][1]
    assert done["outcome"] == "reply" and done["metrics"]["kind"] == "greeting"
    assert "steps" not in done["metrics"]
    question, answer = stored(db, done["conversation_id"])
    assert answer.outcome == "reply" and answer.content == reply["text"]
    assert question.metrics == {"free": True}


def test_help_offers_up_to_four_starters_and_thanks_offers_none(rig, ana, db):
    for name in ("metformin", "atorvastatin", "sertraline", "lisinopril"):
        add_document(db, ana[0], name)
    plans(rig, plan_json(kind="help", reply="I answer from your documents."), plan_json(kind="ack"))
    help_reply = dict(events(rig.ask(ana[1], "what can you do")))["reply"]
    assert len(help_reply["suggestions"]) == 4
    assert all(set(s) == {"label", "question"} for s in help_reply["suggestions"])
    ack = dict(events(rig.ask(ana[1], "thanks")))["reply"]
    assert ack["suggestions"] == [] and ack["kind"] == "ack"
    assert ack["text"] == routes.FALLBACK_REPLIES["ack"]  # the model wrote no reply: the fixed wording


def test_a_missing_greeting_reply_falls_back_to_fixed_wording_with_the_first_name(rig, ana):
    plans(rig, plan_json(kind="greeting", reply="<script>" + "x" * 500))
    reply = dict(events(rig.ask(ana[1], "hello there")))["reply"]
    assert reply["text"].startswith("Hi Ana. Ask me anything")


def test_moderation_decides_before_any_reply_or_step(rig, ana, db):
    plans(rig, plan_json(kind="greeting", reply="Hi"))
    rig.moderator.flagged = {"self-harm/intent"}
    stream = events(rig.ask(ana[1], "hi"))
    assert names(stream) == ["stage", "safety", "done"]
    question, answer = stored(db, stream[-1][1]["conversation_id"])
    assert answer.outcome == "flagged" and "steps" not in answer.metrics and question.metrics == {}


def test_a_declined_question_still_offers_sections_from_a_search(rig, ana):
    plans(rig, plan_json(kind="question", query="warfarin INR", looking="warfarin"))
    rig.moderator.flagged = {"violence"}
    stream = events(rig.ask(ana[1]))
    assert "step" not in names(stream)
    assert dict(stream)["declined"]["suggestions"]


# Clarify and the document the planner names


def test_a_question_for_one_label_with_several_in_scope_asks_which_label(rig, ana, db):
    metformin = add_document(db, ana[0], "metformin")
    metformin.page_count = 38
    db.flush()
    plans(rig, plan_json(needs=True, query="dose"))
    stream = events(rig.ask(ana[1], "What's the dose?"))
    assert names(stream) == ["stage", "clarify", "done"]
    card = stream[1][1]
    assert card["text"] == "Which label do you mean?"
    assert card["options"] == [
        {"document_id": str(metformin.id), "title": "Metformin", "page_count": 38},
        {"document_id": str(ana[2].id), "title": "Warfarin", "page_count": None},
    ]
    assert rig.embedder.queries == [] and rig.script.requests == []
    question, answer = stored(db, stream[-1][1]["conversation_id"])
    assert answer.outcome == "clarify" and answer.metrics["options"] == card["options"]
    assert question.metrics == {"free": True}


def test_with_one_label_in_scope_the_question_is_just_answered(rig, ana):
    plans(rig, plan_json(needs=True, query="warfarin INR"))
    assert events(rig.ask(ana[1]))[-1][1]["outcome"] == "answered"


def test_a_named_document_narrows_the_search_when_none_were_picked(rig, ana, db):
    add_document(db, ana[0], "metformin")
    plans(rig, plan_json(target=1, query="warfarin INR target"))  # titles are sorted: Metformin, Warfarin
    stream = events(rig.ask(ana[1]))
    passages = dict(stream)["passages"]["passages"]
    assert passages and {p["document_title"] for p in passages} == {"Warfarin"}
    assert steps(stream)[1]["text"] == f"Searching your Warfarin label, {len(passages)} matches"
    assert rig.embedder.queries == ["warfarin INR target"]


def test_the_planner_only_sees_documents_the_person_may_search(rig, ana, db, settings):
    ben, ben_headers = account(db, settings)
    add_document(db, ben, "metformin")
    plans(rig, plan_json(target=0, query="dose"))
    events(rig.ask(ben_headers, "What is the dose?"))
    content = rig.script.plans[-1]["messages"][0]["content"]
    assert "Metformin" in content and "Warfarin" not in content


# Live steps


def test_steps_follow_the_work_with_server_facts_and_model_phrases(rig, ana, db):
    plans(
        rig,
        plan_json(
            query="warfarin INR target range",
            looking="the INR target range on warfarin",
            focus="for the target range",
            weighing="what the sections say about INR",
        ),
    )
    stream = events(rig.ask(ana[1]))
    passages = dict(stream)["passages"]["passages"]
    lines = steps(stream)
    kinds = [s["kind"] for s in lines]
    assert lines[0] == {"id": 1, "kind": "looking", "text": "Looking for the INR target range on warfarin"}
    assert lines[1]["text"] == f"Searching your Warfarin label, {len(passages)} matches"
    chosen = passages[:3]
    reading = [s["text"] for s in lines if s["kind"] == "reading"]
    assert len(reading) == len(chosen)
    for text, p in zip(reading, chosen, strict=True):
        assert text.startswith("Reading ") and text.endswith(
            f", page {p['page_start']}, for the target range"
        )
    distinct = len({p["section"] for p in chosen}) >= 2
    assert ("weighing" in kinds) == distinct
    assert kinds[-1] == "writing" and lines[-1]["text"] == "Writing the answer"
    assert [s["id"] for s in lines] == list(range(1, len(lines) + 1))
    done = stream[-1][1]
    assert [(s["kind"], s["text"]) for s in done["metrics"]["steps"]] == [
        (s["kind"], s["text"]) for s in lines
    ]
    _, answer = stored(db, done["conversation_id"])
    assert answer.metrics["steps"] == done["metrics"]["steps"]


def test_one_passage_means_no_weighing_and_the_fallback_wording(rig, ana, db):
    single = add_document(db, ana[0], "single", texts=["warfarin INR target range is 2 to 3"])
    stream = events(rig.ask(ana[1], document_ids=[str(single.id)]))  # planner unavailable
    lines = steps(stream)
    assert [s["kind"] for s in lines] == ["looking", "searching", "reading", "writing"]
    assert lines[0]["text"] == "Understanding your question"
    assert lines[1]["text"] == "Searching your Single label, 1 match"
    assert lines[2]["text"] == "Reading Untitled section, page 1"


def test_a_planner_failure_falls_back_to_the_question_flow(rig, ana):
    rig.script.plan_result = plan_message("{broken", inp=111)
    stream = events(rig.ask(ana[1]))
    done = stream[-1][1]
    assert done["outcome"] == "answered" and done["metrics"]["kind"] == "question"
    assert done["metrics"]["input_tokens"] == 1000 + 111  # the planner's tokens are billed even so


# Follow ups


def test_an_answer_ends_with_two_follow_ups_from_uncited_sections(rig, ana):
    stream = events(rig.ask(ana[1]))  # the answer cites passages 1 and 2
    assert names(stream)[-2:] == ["followups", "done"]
    followups = stream[-2][1]["suggestions"]
    passages = dict(stream)["passages"]["passages"]
    expected = routes.suggestions(
        [
            passage(n, section=None, heading=p["section"], title=p["document_title"])
            for n, p in enumerate(passages[2:], start=3)
        ]
    )
    assert 1 <= len(followups) <= 2
    assert [s["label"] for s in followups] == [s["label"] for s in expected]
    assert all(s["document_id"] == str(ana[2].id) for s in followups)


def test_a_refusal_has_no_follow_ups(rig, ana):
    assert "followups" not in names(events(rig.ask(ana[1], "Who painted the Mona Lisa?")))


# Summary


def test_a_summary_reads_the_main_sections_and_streams_a_cited_summary(rig, ana, db):
    plans(rig, plan_json(kind="summary"))
    rig.script.tokens = ["Warfarin label\n\nIt is an anticoagulant [1].\n\nKey findings\n- Bleeding [2]."]
    stream = events(rig.ask(ana[1], "Summarize the document for me"))
    passages = dict(stream)["passages"]["passages"]
    assert 1 <= len(passages) <= 12
    lines = steps(stream)
    assert lines[0]["kind"] == "looking" and lines[0]["text"] == "Planning a summary of Warfarin"
    reading = [s for s in lines if s["kind"] == "reading"]
    assert [s["text"] for s in reading] == [
        f"Reading {routes.step_section(p)}, page {p.page_start}"
        for p in routes.summary_sections(db, ana[0], ana[2].id)
    ]
    assert [s["kind"] for s in lines[-2:]] == ["summarizing", "writing"]
    assert "searching" not in [s["kind"] for s in lines] and rig.embedder.queries == []
    request = rig.script.requests[-1]
    assert request["system"][0]["text"] == SUMMARY_PROMPT and request["model"] == "claude-opus-5-5"
    done = stream[-1][1]
    assert done["outcome"] == "answered" and done["metrics"]["prompt_version"] == "summary-v1"
    assert done["metrics"]["kind"] == "summary" and [c["number"] for c in done["citations"]] == [1, 2]
    question, _ = stored(db, done["conversation_id"])
    assert question.metrics == {}  # a summary counts as a question


def test_summary_sections_are_one_per_top_level_section_in_page_order(db, ana):
    sections = routes.summary_sections(db, ana[0], ana[2].id)
    tops = [(p.section or p.heading or "").split(".")[0] for p in sections]
    assert len(tops) == len(set(tops))
    assert [p.page_start for p in sections] == sorted(p.page_start for p in sections)
    assert all((p.heading or "").casefold() not in routes.NOT_TOPICS for p in sections)


def test_a_summary_reads_at_most_12_sections(db, ana):
    many = add_document(db, ana[0], "many", texts=[f"part {i}" for i in range(20)])
    assert len(routes.summary_sections(db, ana[0], many.id)) == 12


def test_a_summary_reads_only_documents_the_person_may_see(db, ana, settings):
    ben, _ = account(db, settings)
    assert routes.summary_sections(db, ben, ana[2].id) == []


def test_a_summary_with_several_documents_and_none_named_asks_which(rig, ana, db):
    add_document(db, ana[0], "metformin")
    plans(rig, plan_json(kind="summary"))
    stream = events(rig.ask(ana[1], "summarize the document for me"))
    assert names(stream) == ["stage", "clarify", "done"]


# The daily cap


def test_replies_and_clarify_cards_are_free_but_questions_and_summaries_count(rig, ana, db):
    add_document(db, ana[0], "metformin")
    ana[0].daily_question_limit = 2
    db.flush()
    plans(
        rig,
        plan_json(kind="greeting", reply="Hi"),
        plan_json(kind="help", reply="I answer from your documents."),
        plan_json(kind="ack"),
        plan_json(needs=True),
        plan_json(kind="summary", target=1),
        plan_json(query="warfarin INR"),
    )
    for text in ("hi", "what can you do", "thanks", "What's the dose?"):
        assert rig.ask(ana[1], text).status_code == 200
    assert me(rig, ana[1])["questions_left_today"] == 2
    assert events(rig.ask(ana[1], "Summarize the warfarin label"))[-1][1]["outcome"] == "answered"
    assert me(rig, ana[1])["questions_left_today"] == 1
    assert events(rig.ask(ana[1]))[-1][1]["outcome"] == "answered"
    refused = rig.ask(ana[1], "And in children?")
    assert refused.status_code == 429 and refused.json()["code"] == "daily_limit"


def test_a_repeated_request_id_cannot_make_a_question_free(rig, ana, db):
    plans(rig, plan_json(kind="greeting", reply="Hi"), plan_json(query="warfarin INR"))
    headers = ana[1] | {"X-Request-Id": "replayed-id-123"}
    first = events(rig.ask(headers, "hi"))[-1][1]
    events(rig.ask(headers, conversation_id=first["conversation_id"]))
    assert questions_today(db, ana[0].id) == 1


def test_deleting_a_conversation_carries_only_counted_questions(rig, ana, db):
    plans(rig, plan_json(kind="greeting", reply="Hi"), plan_json(query="warfarin INR"))
    first = events(rig.ask(ana[1], "hi"))[-1][1]
    events(rig.ask(ana[1], conversation_id=first["conversation_id"]))
    assert delete_one(db, ana[0], uuid.UUID(first["conversation_id"])) is True
    tally = db.execute(select(DeletedQuestions.count).where(DeletedQuestions.user_id == ana[0].id))
    assert tally.scalar_one() == 1


# First name


def test_the_first_name_reaches_the_planner_and_the_answer_as_data_only(rig, ana, db):
    ana[0].name = "Ana" + "x" * 60 + " Lovelace"
    db.flush()
    plans(rig, plan_json(query="warfarin INR"))
    events(rig.ask(ana[1]))
    name = "Ana" + "x" * 37
    plan_call, answer_call = rig.script.plans[-1], rig.script.requests[-1]
    assert f"<name>{name}</name>" in plan_call["messages"][0]["content"]
    assert f"<name>{name}</name>" in answer_call["messages"][0]["content"]
    assert "Lovelace" not in json.dumps([plan_call, answer_call])
    assert name not in plan_call["system"] and name not in answer_call["system"][0]["text"]


def test_an_empty_name_sends_no_name(rig, ana, db):
    ana[0].name = "   "
    db.flush()
    plans(rig, plan_json(query="warfarin INR"))
    events(rig.ask(ana[1]))
    assert "<name>" not in json.dumps([rig.script.plans[-1], rig.script.requests[-1]])


# Reopened conversations and the history list


def test_a_reopened_conversation_shows_replies_clarify_cards_and_steps(rig, ana, db):
    metformin = add_document(db, ana[0], "metformin")
    plans(rig, plan_json(kind="greeting", reply="Hi Ana"), plan_json(needs=True), plan_json(target=1))
    first = events(rig.ask(ana[1], "hi"))[-1][1]
    conversation = first["conversation_id"]
    events(rig.ask(ana[1], "What's the dose?", conversation_id=conversation))
    events(rig.ask(ana[1], "warfarin INR target", conversation_id=conversation))
    detail = rig.client.get(f"/api/conversations/{conversation}", headers=ana[1]).json()
    # One transaction in tests gives every row the same time, so replies are found by outcome.
    replies = {m["outcome"]: m for m in detail["messages"] if m["role"] == "assistant"}
    assert set(replies) == {"reply", "clarify", "answered"}
    assert replies["reply"]["content"] == "Hi Ana"
    assert {o["title"] for o in replies["clarify"]["metrics"]["options"]} == {"Metformin", "Warfarin"}
    answered_steps = replies["answered"]["metrics"]["steps"]
    assert answered_steps and all(set(s) == {"kind", "text"} for s in answered_steps)

    # A document deleted since drops out of the reopened options and steps, by title too.
    db.delete(db.get(Document, ana[2].id))
    db.flush()
    detail = rig.client.get(f"/api/conversations/{conversation}", headers=ana[1]).json()
    replies = {m["outcome"]: m for m in detail["messages"] if m["role"] == "assistant"}
    assert replies["clarify"]["metrics"]["options"] == [
        {"document_id": str(metformin.id), "title": "Metformin", "page_count": None}
    ]
    assert "Warfarin" not in json.dumps([replies["clarify"], replies["answered"]])


def test_replies_and_clarify_cards_get_no_history_badge(rig, ana, db):
    add_document(db, ana[0], "metformin")
    plans(rig, plan_json(kind="greeting", reply="Hi"), plan_json(needs=True))
    events(rig.ask(ana[1], "hi"))
    events(rig.ask(ana[1], "What's the dose?"))
    body = rig.client.get("/api/conversations", headers=ana[1]).json()
    assert [item["outcome"] for item in body["items"]] == [None, None]
    for kind in ("cited", "refused"):
        assert rig.client.get(f"/api/conversations?filter={kind}", headers=ana[1]).json()["items"] == []


def test_a_summary_model_failure_is_an_error_and_still_counts(rig, ana, db):
    plans(rig, plan_json(kind="summary"))
    rig.script.error = api_error(529)
    stream = events(rig.ask(ana[1], "Summarize the document for me"))
    assert names(stream)[-2:] == ["error", "done"] and stream[-2][1]["code"] == "answer_failed"
    question, answer = stored(db, stream[-1][1]["conversation_id"])
    assert answer.outcome == "error" and question.metrics == {}


def test_an_uncited_summary_is_shown_as_a_refusal(rig, ana):
    plans(rig, plan_json(kind="summary"))
    rig.script.tokens = ["The sections do not say enough to summarize."]
    stream = events(rig.ask(ana[1], "Summarize the document for me"))
    assert names(stream)[-2:] == ["refusal", "done"] and "followups" not in names(stream)
    assert stream[-1][1]["outcome"] == "refused"


def test_follow_ups_never_repeat_a_section_the_answer_cited():
    found = [
        passage(1, section="2.2", heading="Target INR"),
        passage(2, section="7.1", heading="Diet"),
        passage(3, section="2.2", heading="Target INR"),  # another chunk of a cited section
        passage(4, section="8.1", heading="Pregnancy"),
        passage(5, section="12", heading="Pharmacology"),
    ]
    nearby = routes.followup_passages(found, {1, 2})
    assert [s["label"] for s in routes.suggestions(nearby)] == ["Pregnancy", "Pharmacology"]


def test_a_typed_answer_to_a_clarify_card_reaches_the_planner_with_its_question(rig, ana, db):
    add_document(db, ana[0], "metformin")
    plans(rig, plan_json(needs=True), plan_json(target=1, query="warfarin dose"))
    first = events(rig.ask(ana[1], "What's the dose?"))[-1][1]
    events(rig.ask(ana[1], "the warfarin one", conversation_id=first["conversation_id"]))
    content = rig.script.plans[-1]["messages"][0]["content"]
    assert "What&#x27;s the dose?" in content or "What's the dose?" in content
    assert "Which label do you mean?" in content


def test_the_fallback_greeting_cleans_the_account_name(rig, ana, db):
    ana[0].name = "Ana—**x**"
    db.flush()
    plans(rig, plan_json(kind="greeting"))
    text = dict(events(rig.ask(ana[1], "hi")))["reply"]["text"]
    assert text.startswith("Hi Ana") and not BANNED.search(text)
