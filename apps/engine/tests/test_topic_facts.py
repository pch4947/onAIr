"""특수한 주제의 사실 — 출처가 있는 사실만 갈래 계획에 넣고, 무엇이 실패해도 방송은 지금처럼 간다 (#451)."""
import asyncio
import json
import sqlite3

import pytest

from onair_engine.corners.steps import BLOCK_STEP
from onair_engine.corners.steps import build_prompt as step_prompt
from onair_engine.domain import Material
from onair_engine.inputs.topic_facts import (
    DATE_RULE,
    ENTITY_MARKER,
    PICK_MARKER,
    RECENT_PICK_RULE,
    TAVILY_NEWS_RANGE,
    Doc,
    TavilySource,
    TopicFacts,
    WikiSource,
    parse_entity,
    parse_facts,
    pick_prompt,
)
from onair_engine.inputs.topic_plan import (
    FACT_RULE,
    RECENT_FACT_RULE,
    SOURCED_FACT_RULES,
    Angle,
    TopicPlan,
    build_prompt,
)
from onair_engine.pipeline.llm import LlmError
from onair_engine.prompt_data import TOPIC_FACTS
from onair_engine.telemetry import Telemetry
from test_scheduler import PROFILE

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

    def fetch(self, entity, queries, recent=False):
        self.calls.append((entity, queries, recent))
        if self.error:
            raise self.error
        return self.docs


def _gather(llm, sources, violates=lambda text: None):
    return asyncio.run(TopicFacts(sources, today=lambda: "2026년 12월 9일").gather(llm, "원피스 보신 분들 있나요?",
                                                                                   violates))


# ── 해석 ──────────────────────────────────────────────────────────────

def test_everyday_topic_has_no_entity():
    assert parse_entity('{"entity": null, "q_story": "", "q_news": ""}') == (None, [], False)
    assert parse_entity(ENTITY) == ("원피스 (만화)", ["원피스 등장인물", "원피스 최근 소식"], False)
    recent = json.dumps({"entity": "손흥민", "recent": True, "q_story": "손흥민 일화", "q_news": "2026 손흥민 경기 결과"},
                        ensure_ascii=False)
    assert parse_entity(recent) == ("손흥민", ["손흥민 일화", "2026 손흥민 경기 결과"], True)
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
    assert wiki.calls == tavily.calls == [("원피스 (만화)", ["원피스 등장인물", "원피스 최근 소식"], False)]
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


def test_recent_topic_searches_the_news_query_in_recent_news_only():
    bodies = []

    def get(url, body, headers):
        bodies.append(body)
        return {"results": []}

    TavilySource("k", get).fetch("한국시리즈", ["역대 명승부", "2026 한국시리즈 결과"], recent=True)
    assert "topic" not in bodies[0], "이야깃거리 검색어는 그대로 찾는다"
    assert bodies[1]["topic"] == "news" and bodies[1]["time_range"] == TAVILY_NEWS_RANGE
    TavilySource("k", get).fetch("원피스", ["q1", "q2"])
    assert all("topic" not in body for body in bodies[2:]), "최근 일을 묻지 않으면 뉴스로 좁히지 않는다"


def test_recent_topic_carries_through_gathering_and_picking():
    recent = json.dumps({"entity": "손흥민", "recent": True, "q_story": "a", "q_news": "b"}, ensure_ascii=False)
    llm, source = StepLlm(entity=recent), FakeSource("tavily", DOCS)
    result = _gather(llm, [source])
    assert result.recent and source.calls[0][2] is True
    assert RECENT_PICK_RULE in llm.prompts[1].user
    assert RECENT_PICK_RULE not in pick_prompt("원피스", DOCS, "오늘").user
    assert DATE_RULE in pick_prompt("원피스", DOCS, "오늘").user, "기사의 '8일'에 오늘의 달을 붙였다"

# ── 갈래 계획에 넣기 ──────────────────────────────────────────────────

def test_prompt_with_facts_swaps_the_fact_rule_and_adds_the_block():
    with_facts = build_prompt("원피스", 2, gist_level=3, facts=["루피는 고무 인간이다."]).user
    assert FACT_RULE not in with_facts and all(rule in with_facts for rule in SOURCED_FACT_RULES)
    assert TOPIC_FACTS in with_facts and "<data" in with_facts
    without = build_prompt("원피스", 2, gist_level=3).user
    assert FACT_RULE in without and TOPIC_FACTS not in without


def test_recent_rule_goes_into_the_plan_only_with_facts():
    assert RECENT_FACT_RULE in build_prompt("한국시리즈 보셨나요?", 2, facts=["삼성이 우승했다."], recent=True).user
    assert RECENT_FACT_RULE not in build_prompt("한국시리즈 보셨나요?", 2, facts=["삼성이 우승했다."]).user
    assert RECENT_FACT_RULE not in build_prompt("한국시리즈 보셨나요?", 2, recent=True).user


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
    assert plan.next_angle().sourced, "사실을 넣어 짠 갈래는 대본이 사실을 살리게 표시한다"
    row = sqlite3.connect(tmp_path / "m.sqlite").execute(
        "SELECT entity, facts_json, dropped, error FROM topic_facts_log").fetchone()
    assert row[0] == "원피스 (만화)" and json.loads(row[1])[0]["url"] == DOCS[0].url and row[2] == 2 and row[3] is None


@pytest.mark.parametrize("failure", [LlmError("down"), "형식이 틀린 답"])
def test_plan_goes_on_without_facts_when_gathering_fails(tmp_path, failure):
    llm = StepLlm(entity=failure)
    plan, _ = _plan(tmp_path, llm, TopicFacts([FakeSource("wiki", DOCS)]))
    angle = plan.next_angle()
    assert plan.ready and plan.facts == [] and angle is not None and not angle.sourced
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


# ── 대본에 살리기 ──────────────────────────────────────────────────────
# 갈래에 사실이 있어도 "말할 거리는 재료, 다 쓰지 않아도 된다"는 지시 아래 일반론으로 바뀌었다 (T-031 결과 5)

@pytest.mark.parametrize("sourced", [True, False])
def test_script_keeps_sourced_facts_only_for_sourced_angles(sourced):
    angle = Angle("삼성의 아홉 번째 우승", ("삼성이 4승 1패로 우승했다.",), gist="짧은 시리즈는 흐름이다.", level=3,
                  sourced=sourced)
    block = step_prompt(BLOCK_STEP, Material(topic="한국시리즈", extra={"parts": 3, "angle": angle,
                                                                       "voice_first": True}), PROFILE).user
    talk = step_prompt("talk", Material(topic="한국시리즈", extra={"angle": angle}), PROFILE).user
    keep = "출처로 확인한 사실"
    assert (keep in block and "둘 이상을" in block) is sourced
    assert (keep in talk and "하나 이상" in talk) is sourced
    assert ("소리 내어 읽는 대로 한글로" in block) is sourced, "출처의 숫자·영문 표기를 옮기면 TTS가 튄다"


def test_plan_asks_once_more_when_the_reply_is_not_json(tmp_path):
    class Flaky(StepLlm):
        async def complete(self, prompt, *, max_tokens):
            reply = await super().complete(prompt, max_tokens=max_tokens)
            plans = [p for p in self.prompts if ENTITY_MARKER not in p.user and PICK_MARKER not in p.user]
            return '{"angles": [{"title" "깨짐"}]}' if len(plans) == 1 else reply

    llm = Flaky()
    plan, _ = _plan(tmp_path, llm, None)
    assert plan.ready and plan.next_angle() is not None and len(llm.prompts) == 2
