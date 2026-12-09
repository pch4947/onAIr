"""특수한 주제의 사실 — 출처가 있는 사실만 갈래 계획에 넣고, 무엇이 실패해도 방송은 지금처럼 간다 (#451)."""
import asyncio
import json
import sqlite3

import pytest

from onair_engine.inputs.topic_facts import (
    ENTITY_MARKER,
    PICK_MARKER,
    Doc,
    TavilySource,
    TopicFacts,
    WikiSource,
    parse_entity,
    parse_facts,
)
from onair_engine.inputs.topic_plan import FACT_RULE, SOURCED_FACT_RULES, TopicPlan, build_prompt
from onair_engine.pipeline.llm import LlmError
from onair_engine.prompt_data import TOPIC_FACTS
from onair_engine.telemetry import Telemetry

DOCS = [Doc("wiki", "위키백과: 원피스 (만화)", "https://ko.wikipedia.org/wiki/x", "루피는 고무고무 열매를 먹었다."),
        Doc("tavily", "기사", "https://news.example/a", "실사 시즌 2가 2026년 3월 공개됐다.")]
ENTITY = json.dumps({"entity": "원피스 (만화)", "q_story": "원피스 등장인물", "q_news": "원피스 최근 소식"},
                    ensure_ascii=False)
PICKED = json.dumps([{"text": "루피는 고무고무 열매를 먹어 몸이 늘어난다.", "src": 1},
                     {"text": "실사 시즌 2가 2026년 3월에 공개됐다.", "src": "2"},
                     {"text": "출처 없는 문장", "src": None},
                     {"text": "범위 밖 번호", "src": 9}], ensure_ascii=False)
PLAN = json.dumps({"angles": [{"title": "고무 인간 루피", "points": ["열매", "늘어나는 몸"]},
                              {"title": "실사판", "points": ["시즌 2"]}]}, ensure_ascii=False)


class StepLlm:
    """프롬프트의 표지를 보고 단계별 답을 돌려준다. 답이 예외면 그 단계에서 실패한다."""

    def __init__(self, **replies):
        self.replies = {"entity": ENTITY, "pick": PICKED, "plan": PLAN, **replies}
        self.prompts = []

    async def complete(self, prompt, *, max_tokens):
        self.prompts.append(prompt)
        step = "entity" if ENTITY_MARKER in prompt.user else "pick" if PICK_MARKER in prompt.user else "plan"
        reply = self.replies[step]
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeSource:
    def __init__(self, name, docs=None, error=None):
        self.name, self.docs, self.error, self.calls = name, docs or [], error, []

    def fetch(self, entity, queries):
        self.calls.append((entity, queries))
        if self.error:
            raise self.error
        return self.docs


def _gather(llm, sources, violates=lambda text: None):
    return asyncio.run(TopicFacts(sources, today=lambda: "2026년 12월 9일").gather(llm, "원피스 보신 분들 있나요?",
                                                                                   violates))


# ── 해석 ──────────────────────────────────────────────────────────────

def test_everyday_topic_has_no_entity():
    assert parse_entity('{"entity": null, "q_story": "", "q_news": ""}') == (None, [])
    assert parse_entity(ENTITY) == ("원피스 (만화)", ["원피스 등장인물", "원피스 최근 소식"])
    with pytest.raises(ValueError):
        parse_entity("대상 없음")


def test_facts_without_a_valid_source_number_are_dropped():
    facts, dropped = parse_facts(PICKED, DOCS)
    assert [f.text for f in facts] == ["루피는 고무고무 열매를 먹어 몸이 늘어난다.", "실사 시즌 2가 2026년 3월에 공개됐다."]
    assert [f.url for f in facts] == [DOCS[0].url, DOCS[1].url]
    assert dropped == 2


# ── 모으기 ────────────────────────────────────────────────────────────

def test_gather_picks_sourced_facts_from_all_sources():
    wiki, tavily = FakeSource("wiki", DOCS[:1]), FakeSource("tavily", DOCS[1:])
    llm = StepLlm()
    result = _gather(llm, [wiki, tavily])
    assert result.entity == "원피스 (만화)"
    assert wiki.calls == tavily.calls == [("원피스 (만화)", ["원피스 등장인물", "원피스 최근 소식"])]
    assert len(result.facts) == 2 and result.dropped == 2
    pick = llm.prompts[1].user
    assert "<data" in pick and DOCS[1].text in pick and "2026년 12월 9일" in pick


def test_everyday_topic_skips_the_sources():
    wiki = FakeSource("wiki", DOCS)
    result = _gather(StepLlm(entity='{"entity": null}'), [wiki])
    assert result.entity is None and result.facts == [] and wiki.calls == []


def test_one_failing_source_does_not_stop_the_other():
    result = _gather(StepLlm(), [FakeSource("wiki", error=OSError("down")), FakeSource("tavily", DOCS[1:])])
    assert [f.url for f in result.facts] == [DOCS[1].url]  # 남은 글이 하나라 번호 2부터는 범위 밖이다
    assert result.errors and result.errors[0].startswith("wiki")


def test_no_documents_means_no_pick_call():
    llm = StepLlm()
    result = _gather(llm, [FakeSource("wiki", error=OSError("down"))])
    assert result.facts == [] and len(llm.prompts) == 1


def test_unsafe_facts_are_dropped():
    result = _gather(StepLlm(), [FakeSource("wiki", DOCS)], violates=lambda t: "L2" if "실사" in t else None)
    assert [f.text for f in result.facts] == ["루피는 고무고무 열매를 먹어 몸이 늘어난다."]
    assert result.dropped == 3


# ── 출처 ──────────────────────────────────────────────────────────────

def test_wiki_reads_the_named_page_and_sends_contact():
    calls = []

    def get(url, body, headers):
        calls.append((url, headers))
        return {"query": {"pages": {"1": {"title": "원피스 (만화)", "extract": "개요 문단\n== 각주 ==\n목록"}}}}

    docs = WikiSource("https://radio.example", get).fetch("원피스 (만화)", [])
    assert docs[0].text == "개요 문단" and docs[0].url.startswith("https://ko.wikipedia.org/wiki/")
    assert calls[0][1]["User-Agent"].endswith("(https://radio.example)")


def test_wiki_falls_back_to_search_when_the_page_is_missing_or_ambiguous():
    def get(url, body, headers):
        if "list=search" in url:
            return {"query": {"search": [{"title": "리그 오브 레전드 월드 챔피언십"}]}}
        if "%EB%A1%A4%EB%93%9C%EC%BB%B5" in url:  # 롤드컵
            return {"query": {"pages": {"-1": {"title": "롤드컵", "missing": ""}}}}
        return {"query": {"pages": {"2": {"title": "리그 오브 레전드 월드 챔피언십", "extract": "대회 개요"}}}}

    docs = WikiSource("c", get).fetch("롤드컵", [])
    assert [d.title for d in docs] == ["위키백과: 리그 오브 레전드 월드 챔피언십"]

    def ambiguous(url, body, headers):
        if "list=search" in url:
            return {"query": {"search": []}}
        return {"query": {"pages": {"3": {"title": "x", "extract": "x는 다음을 가리킨다."}}}}

    assert WikiSource("c", ambiguous).fetch("x", []) == []


def test_tavily_searches_each_query_with_the_key():
    calls = []

    def get(url, body, headers):
        calls.append((body["query"], headers["Authorization"]))
        return {"results": [{"title": "t", "url": "u", "content": "본문"}, {"title": "빈", "url": "v", "content": ""}]}

    docs = TavilySource("tvly-key", get).fetch("원피스", ["q1", "q2"])
    assert calls == [("q1", "Bearer tvly-key"), ("q2", "Bearer tvly-key")]
    assert [d.text for d in docs] == ["본문", "본문"]


# ── 갈래 계획에 넣기 ──────────────────────────────────────────────────

def test_prompt_with_facts_swaps_the_fact_rule_and_adds_the_block():
    with_facts = build_prompt("원피스", 2, gist_level=3, facts=["루피는 고무 인간이다."]).user
    assert FACT_RULE not in with_facts and all(rule in with_facts for rule in SOURCED_FACT_RULES)
    assert TOPIC_FACTS in with_facts and "<data" in with_facts
    without = build_prompt("원피스", 2, gist_level=3).user
    assert FACT_RULE in without and TOPIC_FACTS not in without


def _plan(tmp_path, llm, facts):
    telemetry = Telemetry(tmp_path / "m.sqlite", "st_facts")
    plan = TopicPlan(llm, "원피스 보신 분들 있나요?", count=2, violates=lambda t: None, telemetry=telemetry,
                     facts=facts)
    asyncio.run(plan.run())
    return plan, telemetry


def test_plan_puts_gathered_facts_into_the_prompt_and_logs_sources(tmp_path):
    llm = StepLlm()
    facts = TopicFacts([FakeSource("wiki", DOCS)], today=lambda: "2026년 12월 9일")
    plan, _ = _plan(tmp_path, llm, facts)
    assert plan.ready and plan.facts == ["루피는 고무고무 열매를 먹어 몸이 늘어난다.", "실사 시즌 2가 2026년 3월에 공개됐다."]
    assert "루피는 고무고무 열매를 먹어 몸이 늘어난다." in llm.prompts[-1].user
    row = sqlite3.connect(tmp_path / "m.sqlite").execute(
        "SELECT entity, facts_json, dropped, error FROM topic_facts_log").fetchone()
    assert row[0] == "원피스 (만화)" and json.loads(row[1])[0]["url"] == DOCS[0].url and row[2] == 2 and row[3] is None


@pytest.mark.parametrize("failure", [LlmError("down"), "형식이 틀린 답"])
def test_plan_goes_on_without_facts_when_gathering_fails(tmp_path, failure):
    llm = StepLlm(entity=failure)
    plan, _ = _plan(tmp_path, llm, TopicFacts([FakeSource("wiki", DOCS)]))
    assert plan.ready and plan.facts == [] and plan.next_angle() is not None
    assert FACT_RULE in llm.prompts[-1].user
    error = sqlite3.connect(tmp_path / "m.sqlite").execute("SELECT error FROM topic_facts_log").fetchone()[0]
    assert error


def test_plan_goes_on_without_facts_when_gathering_is_slow(tmp_path, monkeypatch):
    monkeypatch.setattr("onair_engine.inputs.topic_plan.FACTS_WAIT_SEC", 0.05)

    class Slow:
        async def gather(self, llm, topic, violates):
            await asyncio.sleep(1)

    llm = StepLlm()
    plan, _ = _plan(tmp_path, llm, Slow())
    assert plan.ready and plan.facts == [] and FACT_RULE in llm.prompts[-1].user


def test_plan_without_a_facts_source_is_unchanged(tmp_path):
    llm = StepLlm()
    _plan(tmp_path, llm, None)
    assert len(llm.prompts) == 1 and FACT_RULE in llm.prompts[0].user
