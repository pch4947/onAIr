"""긴 사연 — 200자를 넘는 문자는 앞부분만 그대로 읽고 나머지는 간추린다 (CORNER_DESIGN 5.3절, #401)."""
import asyncio
import sqlite3
from pathlib import Path

import pytest

from onair_engine.corners.steps import (
    HEAD_MAX_CHARS,
    LONG_STEP,
    STEP_KINDS,
    build_prompt,
    message_step,
    read_head,
)
from onair_engine.domain import ListenerRequest, Material, Script, StationConfig, StationProfile
from onair_engine.engine import EngineSettings, StationEngine
from onair_engine.eval.runner import Scenario, _material
from onair_engine.inputs.inbox import MessageInbox
from onair_engine.inputs.rules import load_chat_rules
from onair_engine.pipeline.llm import DummyLlmClient, detect_step
from onair_engine.pipeline.pipeline import read_aloud

ROOT = Path(__file__).resolve().parent.parent
PROFILE = StationProfile(dj_name="테스트", tone="차분한 존댓말", concept="테스트 방송")
RULES = load_chat_rules(ROOT / "config" / "chat_rules.yaml")

HEAD = "아빠랑 말을 안 한 지 삼 년이 됐습니다."
LONG = (HEAD + " 대학을 그만두고 요리를 하겠다고 했을 때 아빠는 그럴 거면 집에서 나가라고 하셨고, 저는 정말로 나왔어요. "
        "그 뒤로 명절에도 엄마하고만 통화했습니다. 지난주에 엄마한테서 전화가 왔는데, 아빠가 제가 일하는 식당 앞까지 "
        "왔다가 그냥 돌아가셨대요. 들어오지는 못하고 유리창 너머로 제가 일하는 것만 보고 가셨다고요. 올해가 가기 전에 "
        "아빠한테 제가 만든 갈치조림을 한 번 드리고 싶어요. 막상 전화를 걸려니 손이 안 떨어집니다.")
SUMMARY = "요리를 하겠다고 집을 나온 뒤로 아버지와 연락을 끊고 지내셨대요. 올해가 가기 전에 직접 만든 음식을 드리고 싶다고 하셨어요."
SHORT = "오늘 시험 끝났어요"


# ── 앞부분과 단계 고르기 ─────────────────────────────────────────────

def test_long_fixture_is_over_the_whole_read_length():
    assert RULES.message_whole_chars < len(LONG) <= RULES.message_max_chars == 1000


def test_head_is_the_first_sentence():
    assert read_head(LONG) == HEAD


def test_head_takes_the_second_sentence_when_the_first_is_only_a_greeting():
    assert read_head("안녕하세요. 사연이 좀 깁니다. 저는 마흔둘이고 달리기를 시작했어요.") == "안녕하세요. 사연이 좀 깁니다."


def test_head_of_a_message_without_sentence_marks_is_its_opening():
    body = "디제이님 저 오늘 진짜 너무 속상해서 처음으로 사연 보내봐요ㅠㅠ 올해 목표가 운전면허 따는 거였는데 " * 3
    assert read_head(body) == body[:HEAD_MAX_CHARS].rstrip() and len(read_head(body)) <= HEAD_MAX_CHARS


def test_head_stops_at_a_line_break():
    assert read_head("오늘은 조금 긴 이야기를 적어 봅니다\n\n지난주에 있었던 일이에요.") == "오늘은 조금 긴 이야기를 적어 봅니다"


def test_message_at_the_whole_read_length_is_read_whole_and_one_char_more_is_summarized():
    at_limit = "가" * RULES.message_whole_chars
    assert message_step(at_limit, RULES.message_whole_chars) == ("text_read", at_limit)
    step, must_read = message_step(LONG, RULES.message_whole_chars)
    assert (step, must_read) == (LONG_STEP, HEAD)
    assert message_step(at_limit + "가", RULES.message_whole_chars)[0] == LONG_STEP


# ── 프롬프트 ────────────────────────────────────────────────────────

def test_long_prompt_tells_to_read_the_opening_and_summarize_the_rest():
    user = build_prompt(LONG_STEP, Material(items=[{"nickname": "밤샘러", "body": LONG}]), PROFILE).user
    instructions = user.split("<data", 1)[0]
    assert detect_step(user) == LONG_STEP
    assert "첫 한두 문장" in instructions and "그대로 읽는다" in instructions and "간추려" in instructions
    # 닉네임을 먼저 알린다 — 사연부터 읽으면 DJ의 말처럼 들린다
    assert instructions.index("닉네임으로 알린다") < instructions.index("첫 한두 문장")
    assert "누구의 것인지 밝혀 옮긴다" in instructions and "세 번까지만" in instructions
    assert "사연에 없는 내용을 덧붙이거나 뜻을 바꾸지 않는다" in instructions
    assert "닉네임: 밤샘러" in user and LONG in user
    assert LONG not in instructions, "사연은 데이터 블록에만 넣는다"


def test_long_step_runs_longer_than_whole_read_and_takes_no_chat():
    assert STEP_KINDS[LONG_STEP].seconds == (20, 60) and STEP_KINDS["text_read"].seconds == (8, 25)
    quote = ListenerRequest(request_id="c1", kind="chat", body="저도요", requester_ref="u", received_at=1.0)
    with pytest.raises(ValueError, match="인용"):
        build_prompt(LONG_STEP, Material(items=[{"body": LONG}], quotes=[quote]), PROFILE)


# ── 낭독 검사 ───────────────────────────────────────────────────────

def test_summarized_script_passes_on_the_opening_but_not_on_the_whole_message():
    script = f"밤샘러 님이 보내 주신 사연이에요. {HEAD} {SUMMARY} 첫마디는 짧아도 괜찮을 것 같아요."
    assert read_aloud(read_head(LONG), script)
    assert not read_aloud(LONG, script), "전체를 보면 간추린 대본은 낭독 누락이다"


def test_script_that_only_summarizes_is_missing():
    assert not read_aloud(read_head(LONG), f"밤샘러 님이 긴 사연을 보내 주셨어요. {SUMMARY}")


# ── 받은편지함 ──────────────────────────────────────────────────────

def test_inbox_takes_messages_up_to_a_thousand_chars():
    inbox = MessageInbox(max_chars=RULES.message_max_chars)
    for rid, n in (("ok", 1000), ("over", 1001)):
        inbox.add(ListenerRequest(request_id=rid, kind="message", body="가나다라 " * 200 + "마" * (n - 1000),
                                  requester_ref=rid, received_at=1.0))
    assert [len(req.body) for req in inbox.items] == [1000, 1001]
    assert [m["request"].request_id for m in inbox.take(5)] == ["ok"]


# ── 편성 관리자까지 ─────────────────────────────────────────────────

class Capture:
    def __init__(self):
        self.segments, self.states = [], []

    async def publish_segment(self, sub):
        self.segments.append(sub)

    async def notify_request_state(self, request_id, state):
        self.states.append((request_id, str(state)))

    async def notify_station(self, event_type, payload):
        pass


class Llm:
    """긴 사연 단계에서는 정해 준 대본을, 그 밖에는 더미 대본을 쓴다. 프롬프트를 단계와 함께 적어 둔다."""

    def __init__(self, long_script: str | None = None):
        self.seen: list[tuple[str | None, str]] = []
        self._long = long_script
        self._dummy = DummyLlmClient(delay_sec=0)

    async def generate(self, prompt):
        step = detect_step(prompt.user)
        self.seen.append((step, prompt.user))
        if step == LONG_STEP and self._long is not None:
            return Script(text=self._long)
        return await self._dummy.generate(prompt)


def _broadcast(tmp_path, llm, bodies, segments=10):
    cfg = StationConfig(station_id="st_test", profile=PROFILE, broadcast_minutes=30, format="talk",
                        corners=["text_corner", "topic_talk"])
    settings = EngineSettings(audio_dir=tmp_path / "audio", sqlite_path=tmp_path / "metrics.sqlite",
                              safety_rules_path=ROOT / "config" / "safety_rules.yaml",
                              chat_rules_path=ROOT / "config" / "chat_rules.yaml",
                              formats_dir=ROOT / "config" / "formats", target_buffer_sec=1e9)
    transport = Capture()
    engine = StationEngine(cfg, settings, transport)
    engine.scheduler.pipeline.llm = llm

    async def scenario():
        reqs = [await engine.submit_request("message", body, f"u{i}", nickname=f"청취자{i}")
                for i, body in enumerate(bodies)]
        await engine.run(max_segments=segments)
        return reqs

    reqs = asyncio.run(scenario())
    engine.telemetry.close()
    return transport, reqs


def _states(transport, req):
    return [state for rid, state in transport.states if rid == req.request_id]


def _quote_rows(tmp_path):
    db = sqlite3.connect(tmp_path / "metrics.sqlite")
    try:
        return db.execute("SELECT step, kind, result, chat FROM quote_log ORDER BY at").fetchall()
    finally:
        db.close()


def test_long_message_goes_to_the_summarizing_step_and_short_one_is_read_whole(tmp_path):
    llm = Llm(f"청취자0 님의 사연이에요. {HEAD} {SUMMARY} 전화는 첫마디만 넘기면 될 거예요.")
    transport, (long_req, short_req) = _broadcast(tmp_path, llm, [LONG, SHORT])
    by_step = {step: user for step, user in llm.seen if step in (LONG_STEP, "text_read")}
    assert LONG in by_step[LONG_STEP] and SHORT in by_step["text_read"]
    assert _states(transport, long_req)[-1] == _states(transport, short_req)[-1] == "generated"
    assert sum(s.request_ref == long_req.request_id for s in transport.segments) == 1
    # 검사한 글은 긴 사연은 앞부분, 짧은 문자는 전체다
    assert (LONG_STEP, "read", "ok", HEAD) in _quote_rows(tmp_path)
    assert ("text_read", "read", "ok", SHORT) in _quote_rows(tmp_path)


def test_long_message_whose_opening_is_not_read_is_returned_once_then_rejected(tmp_path):
    llm = Llm(f"긴 사연을 보내 주셨어요. {SUMMARY}")
    transport, (long_req,) = _broadcast(tmp_path, llm, [LONG], segments=14)
    states = _states(transport, long_req)
    assert states[-1] == "rejected" and states.count("generating") == 2
    assert not any(s.request_ref == long_req.request_id for s in transport.segments)


def test_dummy_script_reads_the_opening_of_a_long_message(tmp_path):
    transport, (long_req,) = _broadcast(tmp_path, Llm(), [LONG])
    assert _states(transport, long_req)[-1] == "generated"


# ── 평가 도구 ───────────────────────────────────────────────────────

def test_long_eval_cases_are_all_over_the_whole_read_length_and_under_the_limit():
    scenario = Scenario.load(ROOT / "config" / "eval_cases_long.yaml")
    assert set(scenario.sequence) == {LONG_STEP} and len(scenario.sequence) == len(scenario.stories)
    for story in scenario.stories:
        assert RULES.message_whole_chars < len(story["body"]) <= RULES.message_max_chars, story["id"]


def test_eval_checks_the_same_text_as_the_broadcast():
    stories = [{"id": "a", "body": LONG}, {"id": "b", "body": SHORT}, {"id": "c", "body": LONG}]
    scenario = Scenario(sequence=[], tracks=[], news=[], stories=stories)
    it = iter(stories)
    long_m, _ = _material(LONG_STEP, scenario, it, iter([]), iter([]), iter([]))
    short_m, _ = _material("text_read", scenario, it, iter([]), iter([]), iter([]))
    story_m, _ = _material("story", scenario, it, iter([]), iter([]), iter([]))
    assert (long_m.must_read, short_m.must_read, story_m.must_read) == (HEAD, SHORT, None)
