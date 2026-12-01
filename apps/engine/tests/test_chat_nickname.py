"""채팅을 읽을 때 닉네임을 불러 주는 경우를 넣는다 (2026-12-01 청취 뒤 의견, #399, T-027)."""
import time

import pytest

from onair_engine.corners.steps import (
    ANSWER_QUOTE_RULE,
    NAME_FORM,
    QUOTE_RULE,
    build_prompt,
    spoken_name,
)
from onair_engine.domain import ListenerRequest, Material
from onair_engine.inputs.rules import load_chat_rules
from onair_engine.pipeline.pipeline import quoted
from test_scheduler import PROFILE, _engine


def _chat(body: str, rid: str = "c1", nickname: str | None = "밤샘러") -> ListenerRequest:
    return ListenerRequest(request_id=rid, kind="chat", body=body, requester_ref=rid, received_at=time.time(),
                           nickname=nickname)


@pytest.mark.parametrize(("nickname", "name"), [
    ("밤샘러", "밤샘러"), (" 귤  러버 ", "귤 러버"), ("moon", "moon"), ("철수99", "철수99"),
    (None, None), ("", None), ("익명", None), ("ㅇㅇ", None), ("12345", None), ("user_1234", None),
    ("가", None), ("밤샘러20261201", None), ("이름이아주아주길어서부르기힘든닉네임", None), ("밤샘러❤", None),
])
def test_only_names_that_can_be_said_aloud_are_called(nickname, name):
    assert spoken_name(nickname) == name


def _scheduler(tmp_path, every: int = 3):
    engine, _ = _engine(tmp_path, corners=["topic_talk"])
    scheduler = engine.scheduler
    scheduler.chat_rules = scheduler.chat_rules.model_copy(
        update={"quote_name_every": every, "name_forms": ["○○ 님이 ~라고", "○○ 님, ~라고"]})
    return scheduler


def test_every_third_ment_that_takes_a_chat_calls_the_nickname(tmp_path):
    scheduler = _scheduler(tmp_path)
    seen = []
    for n in range(6):
        material = Material(quotes=[_chat("저는 팥이에요", f"c{n}")])
        scheduler._rotate_quote_form(material)
        seen.append((material.extra.get("quote_name"), material.extra.get("quote_names")))
    assert seen[:2] == [(None, None)] * 2 and seen[3:5] == [(None, None)] * 2
    assert seen[2] == ("○○ 님이 ~라고", {"c2": "밤샘러"}) and seen[5] == ("○○ 님, ~라고", {"c5": "밤샘러"})


def test_names_are_not_called_when_off_or_unusable_or_picking_answers(tmp_path):
    off = _scheduler(tmp_path / "off", every=0)
    every = _scheduler(tmp_path / "on", every=1)
    every._violates = lambda text: "l2" if "금칙어" in text else None
    cases = [
        (off, Material(quotes=[_chat("저는 팥이에요")])),
        (every, Material(quotes=[_chat("저는 팥이에요", nickname="익명"), _chat("슈크림이요", "c2", nickname=None)])),
        (every, Material(quotes=[_chat("저는 팥이에요")], extra={"optional_quotes": True})),
        (every, Material(quotes=[_chat("저는 팥이에요", nickname="금칙어")])),  # L2에 걸리는 닉네임
    ]
    for scheduler, material in cases:
        scheduler._rotate_quote_form(material)
        assert "quote_names" not in material.extra and "quote_name" not in material.extra
    mixed = Material(quotes=[_chat("저는 팥이에요"), _chat("슈크림이요", "c2", nickname="ㅇㅇ")])
    every._rotate_quote_form(mixed)
    assert "quote_names" not in mixed.extra, "하나라도 부를 수 없으면 부르지 않는다 — 섞으면 '닉네임 없는 분은'이 나온다"
    both = Material(quotes=[_chat("저는 팥이에요"), _chat("슈크림이요", "c2", nickname="귤러버")])
    every._rotate_quote_form(both)
    assert both.extra["quote_names"] == {"c1": "밤샘러", "c2": "귤러버"}


def test_prompt_puts_the_nickname_in_the_chat_block_and_asks_to_call_it():
    material = Material(topic="겨울 간식", quotes=[_chat("저는 붕어빵은 팥이에요"), _chat("슈크림이요", "c2", "귤러버")],
                        extra={"quote_names": {"c1": "밤샘러", "c2": "귤러버"}, "quote_name": "○○ 님, ~라고",
                               "quote_forms": ("~라는 글", "~라고 보내 주신 분", "~냐는 질문")})
    user = build_prompt("talk", material, PROFILE).user
    assert "밤샘러 님의 채팅: 저는 붕어빵은 팥이에요\n귤러버 님의 채팅: 슈크림이요" in user
    assert "'○○ 님, ~라고'처럼 닉네임을 불러" in user and "닉네임이 적히지 않은" not in user
    assert "닉네임이나 아이디는 말하지 않는다" not in user
    rule = user.split("밤샘러 님의 채팅")[0]
    assert "밤샘러" not in rule, "닉네임은 외부 텍스트다 — 지시문에 넣지 않는다"


def test_prompt_is_unchanged_when_no_name_is_called():
    material = Material(topic="겨울 간식", quotes=[_chat("저는 붕어빵은 팥이에요")])
    user = build_prompt("talk", material, PROFILE).user
    assert QUOTE_RULE in user and "밤샘러" not in user
    half = Material(topic="겨울 간식", quotes=[_chat("저는 팥이에요"), _chat("슈크림이요", "c2", None)],
                    extra={"quote_names": {"c1": "밤샘러"}, "quote_name": "○○ 님, ~라고"})
    assert "밤샘러" not in build_prompt("talk", half, PROFILE).user, "한 건에만 닉네임이 있으면 부르지 않는다"
    answers = Material(topic="겨울 간식", quotes=[_chat("저는 팥이에요")],
                       extra={"asked": "붕어빵은 팥인가요?", "optional_quotes": True, "quote_names": {"c1": "밤샘러"}})
    user = build_prompt("talk_resume", answers, PROFILE).user
    assert ANSWER_QUOTE_RULE in user and "밤샘러" not in user, "답을 골라 받는 멘트는 닉네임을 부르지 않는다"


def test_calling_the_nickname_counts_as_naming_the_listener():
    """닉네임을 부르며 풀어 말한 인용을 받지 않은 것으로 보면 되돌려 다음 멘트가 또 받는다."""
    chat = "퇴근길에 붕어빵 세 마리 사서 집 가는 길에 다 먹었어요"
    script = "밤샘러 님이 퇴근길에 붕어빵 세 마리를 다 드셨대요. 따뜻할 때 먹는 게 제일이죠."
    assert not quoted(chat, script) and quoted(chat, script, "밤샘러")
    assert not quoted("내일 출근하기 싫어요", script, "밤샘러"), "닉네임만 부르고 글은 받지 않았다"


def test_operating_rules_call_names_and_keep_a_default_form():
    rules = load_chat_rules("config/chat_rules.yaml")
    assert rules.quote_name_every >= 2 and all("○○" in form for form in rules.name_forms)
    assert "○○" in NAME_FORM
