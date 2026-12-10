"""입버릇이 방송에 들리게 한다 — 되풀이로 세지 않고, 한동안 안 썼으면 쓸 차례라고 알린다 (#454)."""
import asyncio
from pathlib import Path

from onair_engine.domain import (
    GenerationJob,
    ListenerRequest,
    Material,
    Prompt,
    Script,
    StationProfile,
)
from onair_engine.pipeline.pipeline import SIGNATURE_GAP, GenerationPipeline
from onair_engine.pipeline.repeats import WornPhrases, has_phrase
from onair_engine.pipeline.safety import SafetyChecker
from onair_engine.pipeline.tts import make_tts
from onair_engine.telemetry import Telemetry

RULES = Path(__file__).resolve().parent.parent / "config" / "safety_rules.yaml"
PROFILE = StationProfile(dj_name="도도", tone="편한 반말", concept="수다 라디오", signature_phrases=["그치 그치"])
TURN = "한동안 입버릇을 쓰지 않았다"


def test_signature_phrase_is_not_counted_as_worn():
    """세던 때는 세 어절 입버릇이 두 멘트에 나오면 '다시 쓰지 않는다' 목록에 올랐다."""
    worn = WornPhrases()
    own = ["그 대목이 궁금해"]
    worn.add("그 대목이 궁금해, 다들 어떻게 봤어?", own=own)
    worn.add("이번 곡도 그 대목이 궁금해 미리 들어 봤어.", own=own)
    worn.add("그 대목이 궁금해, 오늘 사연도 보자.", own=own)
    assert worn.worn() == []


def test_phrases_do_not_join_across_the_signature():
    """입버릇을 걷어 낸 자리 앞뒤 어절을 이어서 묶지 않는다 — 대본에 없던 말이 생긴다."""
    worn = WornPhrases()
    for _ in range(3):
        worn.add("오늘 밤엔 그치 그치 다 같이 쉬어 보자", own=["그치 그치"])
    assert all("밤엔 다" not in p for p in worn.worn())
    assert "다 같이 쉬어 보자" in worn.worn(), "입버릇 밖의 되풀이는 그대로 센다"


def test_mood_word_inside_the_signature_is_not_counted():
    """새벽의 입버릇 '천천히 가요'는 분위기 낱말 '천천히'에 걸려 세 번 쓰면 막혔다. 입버릇 밖의 '천천히'는 센다."""
    worn = WornPhrases()
    for _ in range(3):
        worn.add("오늘도 천천히 가요.", own=["천천히 가요"])
    assert worn.worn_words() == []
    for _ in range(3):
        worn.add("문제를 천천히 읽어 봐요.", own=["천천히 가요"])
    assert worn.worn_words() == ["천천히"]


def test_has_phrase_ignores_spaces_and_punctuation():
    assert has_phrase("좋아, 가자, 가자! 다음 곡이야", ["가자 가자!"])
    assert not has_phrase("가자! 다음 곡이야", ["가자 가자!"])
    assert not has_phrase("아무 말", [""]), "빈 입버릇은 어디에나 든 것으로 치지 않는다"


# ── 파이프라인 ────────────────────────────────────────────────────────

class Scripted:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.prompts: list[Prompt] = []

    async def generate(self, prompt: Prompt) -> Script:
        self.prompts.append(prompt)
        return Script(text=self.outputs.pop(0))


def _pipeline(tmp_path, llm, profile=PROFILE) -> GenerationPipeline:
    return GenerationPipeline(
        station_id="st_test", profile=profile, llm=llm, tts=make_tts("dummy"), safety=SafetyChecker(RULES),
        telemetry=Telemetry(tmp_path / "metrics.sqlite", "st_test"), audio_root=tmp_path / "audio",
        recent_segments=2)


def _job(n: int, *, plain: bool = False, step: str = "talk", must_read: str | None = None) -> GenerationJob:
    material = Material(topic="시험 기간", must_read=must_read)
    if must_read:
        material.items = [{"nickname": "평가", "body": must_read}]
    return GenerationJob(job_id=f"job_{n}", corner_type="topic_talk", step=step, material=material, plain=plain)


def _run(pipeline: GenerationPipeline, jobs: list[GenerationJob]) -> None:
    async def run():
        for job in jobs:
            await pipeline.run(job)

    asyncio.run(run())
    pipeline.telemetry.close()


def test_turn_comes_after_gap_without_signature_and_resets_when_used(tmp_path):
    plain_talk = [f"오늘 이야기 {n}번째예요." for n in range(SIGNATURE_GAP)]
    llm = Scripted(*plain_talk, "그치 그치, 나도 그래.", "다음 이야기예요.")
    pipeline = _pipeline(tmp_path, llm)
    _run(pipeline, [_job(n) for n in range(SIGNATURE_GAP + 2)])
    assert all(TURN not in p.system for p in llm.prompts[:SIGNATURE_GAP])
    turn = llm.prompts[SIGNATURE_GAP].system
    assert TURN in turn and "그치 그치" in turn and "마지막 문장에는 넣지 않는다" in turn
    assert TURN not in llm.prompts[SIGNATURE_GAP + 1].system, "썼으면 다시 기다린다"


def test_no_turn_for_news_reading_or_personas_without_signature(tmp_path):
    texts = [f"이야기 {n}" for n in range(SIGNATURE_GAP)]
    llm = Scripted(*texts, "기상청에 따르면 내일 비가 옵니다.", "평가 님 글이에요. 오늘 시험 끝났어요.")
    pipeline = _pipeline(tmp_path, llm)
    _run(pipeline, [*(_job(n) for n in range(SIGNATURE_GAP)), _job(90, plain=True, step="news_item"),
                    _job(91, step="text_read", must_read="오늘 시험 끝났어요.")])
    assert TURN not in llm.prompts[-2].system, "뉴스는 주관 금지 코너다"
    assert TURN not in llm.prompts[-1].system, "그대로 읽을 글이 있는 멘트다"

    bare = Scripted(*[f"이야기 {n}" for n in range(SIGNATURE_GAP + 1)])
    other = _pipeline(tmp_path / "bare", bare, StationProfile(dj_name="새벽", tone="차분한 존댓말", concept="스터디"))
    _run(other, [_job(n) for n in range(SIGNATURE_GAP + 1)])
    assert all(TURN not in p.system for p in bare.prompts)


def test_turn_waits_for_a_script_that_does_not_answer_listeners(tmp_path):
    """메뚜기 시절 이야기를 한 채팅을 읽고 "무야호"라고 했다 — 차례는 DJ 혼자 말하는 멘트까지 미룬다 (T-033)."""
    chat = "유재석 메뚜기 시절이 제일 웃겼어요"
    llm = Scripted(*[f"이야기 {n}" for n in range(SIGNATURE_GAP)], f"{chat}라는 분이 있네요.", "신청곡이에요.", "내 이야기야.")
    quoted, request = _job(90), _job(91)
    quoted.material.quotes = [ListenerRequest(request_id="r1", kind="chat", body=chat, requester_ref="u1", received_at=0.0)]
    request.material.feature_ref = "song_1"
    _run(_pipeline(tmp_path, llm), [*(_job(n) for n in range(SIGNATURE_GAP)), quoted, request, _job(92)])
    assert TURN not in llm.prompts[-3].system and TURN not in llm.prompts[-2].system
    assert TURN in llm.prompts[-1].system


def test_persona_switch_restarts_the_count(tmp_path):
    llm = Scripted(*[f"이야기 {n}" for n in range(SIGNATURE_GAP + 1)])
    pipeline = _pipeline(tmp_path, llm)

    async def run():
        for n in range(SIGNATURE_GAP):
            await pipeline.run(_job(n))
        pipeline.switch_persona(PROFILE, make_tts("dummy"))
        await pipeline.run(_job(99))

    asyncio.run(run())
    pipeline.telemetry.close()
    assert TURN not in llm.prompts[-1].system, "새 DJ의 첫 멘트다 — 이전 DJ가 안 쓴 것을 물려받지 않는다"
