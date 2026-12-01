"""지난 곡 때 온 채팅을 다음 곡 뒤에 읽지 않는다 (2026-12-01 청취, #392, CORNER_DESIGN 5.1.6절).

A곡이 나가는 동안 온 글을 B곡까지 끝난 뒤에 "A 들으실 때 ~라고 남겨 주신 분"으로 읽었다. 곡 뒤에 읽는 글은
그 앞 곡이 끝난 뒤에 온 것만이고, 온 순서대로 고른다. 엔딩 곡 앞에서는 채팅을 청하지 않는다.
"""
import asyncio
import time

from onair_engine.corners.run import PlannedStep
from onair_engine.corners.steps import (
    ASK_RULE,
    CLOSING_NO_ASK_RULE,
    INTRO_NO_ASK_RULE,
    build_prompt,
)
from onair_engine.domain import ABOUT_SELF, ABOUT_SONG, ABOUT_TALK, Material, RequestState
from onair_engine.inputs.selector import ARRIVAL, QuoteSelector
from onair_engine.scheduler.scheduler import Asked
from test_late_reactions import _chat, _pool
from test_listener_talk import QUESTION, TRACK, _asking
from test_scheduler import PROFILE, _engine


def _intro(scheduler, **track):
    spec = scheduler.fmt.corner("music_intro")
    return asyncio.run(scheduler._build_job(PlannedStep(spec, spec.steps[0], [dict(TRACK, **track)], None)))


def _watched(tmp_path):
    scheduler, _ = _asking(tmp_path)
    states: list[tuple[str, RequestState]] = []
    scheduler.telemetry.log_request_state = lambda rid, state: states.append((rid, state))
    return scheduler, states


def _expired(states) -> set[str]:
    return {rid for rid, state in states if state == RequestState.EXPIRED}


# ── 후보 풀 ───────────────────────────────────────────────────────────

def test_pool_drops_whatever_came_before_the_boundary():
    pool = _pool()
    story = _chat("퇴근길에 붕어빵 세 마리 샀어요", "story", about=ABOUT_SELF, at=100.0)
    song = _chat("노래 너무 포근하네요", "song", about=ABOUT_SONG, at=100.0)
    later = _chat("저는 호빵파예요", "later", about=ABOUT_SELF, at=200.0)
    for chat in (story, song, later):
        pool.add(chat)
    assert pool.expire(210.0, None) == [], "경계가 없으면 창만 본다"
    pool.since = 150.0
    assert pool.expire(210.0, None) == [story, song], "혼자 뜻이 통하는 글도, 분위기로 전할 반응도 받지 않는다"
    assert pool.items == [later]


# ── 곡의 경계 ─────────────────────────────────────────────────────────

def test_chat_from_the_song_before_is_not_read_after_the_next_song(tmp_path):
    """A곡 때 온 글은 A가 끝난 뒤의 말에서만 받는다 — B곡 소개를 만들고 나면 받지 않는다."""
    scheduler, states = _watched(tmp_path)
    now = time.time()
    song_a = _intro(scheduler)
    assert scheduler._chat_since() is None, "곡이 하나뿐이면 가를 앞 곡이 없다"
    # A는 190초 전에 끝났다
    scheduler.timeline.append("seg_a", song_a.anchor, 10_000, now - 400, track_ref="yt:abc", track_ms=200_000)
    for chat in (_chat("전 꼬리부터요", "during_a", about=ABOUT_TALK, at=now - 250, anchor_id=song_a.anchor.id),
                 _chat("이 노래 가사가 너무 좋아요", "song_a", about=ABOUT_SONG, at=now - 240,
                       anchor_id=song_a.anchor.id),
                 _chat("퇴근길에 붕어빵 세 마리 샀어요", "story_a", about=ABOUT_SELF, at=now - 230),
                 _chat("집에 와서 귤 까먹는 중이에요", "story_a2", about=ABOUT_SELF, at=now - 220),
                 _chat("저는 호빵은 야채만 먹어요", "after_a", about=ABOUT_SELF, at=now - 100)):
        scheduler.pool.add(chat)
    song_b = _intro(scheduler, track_ref="yt:def", title="밤 산책")
    assert [q.request_id for q in song_b.material.quotes] == ["story_a"], \
        "B곡 소개는 B 앞에 나간다 — A 때 온 글을 받을 마지막 자리다. 먼저 온 글부터 받는다"
    assert scheduler._chat_since() == now - 400 + 10 + 200
    assert _expired(states) == {"during_a", "song_a", "story_a2"}
    assert [r.request_id for r in scheduler.pool.items] == ["after_a"], "A가 끝난 뒤에 온 글은 B 뒤에도 받는다"


def test_chat_during_a_song_is_dropped_when_the_next_song_follows_at_once(tmp_path):
    """곡 뒤에 말 없이 곡이 이어지면(신청곡, 음악 형식) A 때 온 글을 읽을 자리는 B 뒤뿐이다 — 읽지 않는다."""
    scheduler, states = _watched(tmp_path)
    scheduler.intensity = scheduler.fmt.intensity["low"]
    scheduler._last_quote_at = time.time()  # 인용 간격이 남아 B곡 소개가 받지 못한다
    now = time.time()
    song_a = _intro(scheduler)
    scheduler.timeline.append("seg_a", song_a.anchor, 10_000, now - 60, track_ref="yt:abc", track_ms=200_000)
    scheduler.pool.add(_chat("노래 너무 포근하네요", "early", about=ABOUT_SONG, at=now - 30,
                             anchor_id=song_a.anchor.id))
    _intro(scheduler, track_ref="yt:def", requested=True)  # A가 아직 150초 남았을 때 B 소개를 만든다
    assert _expired(states) == {"early"}
    scheduler.pool.add(_chat("이 부분 진짜 좋다", "late", about=ABOUT_SONG, at=now + 5, anchor_id=song_a.anchor.id))
    asyncio.run(scheduler._expire_inputs(now + 6))
    assert _expired(states) == {"early", "late"}, "B 소개를 만든 뒤 A가 끝나기 전에 온 글도 마찬가지다"


def test_first_song_counts_as_a_song(tmp_path):
    engine, _ = _engine(tmp_path, first_song={"track_ref": "yt:first", "title": "첫 곡", "artist": "모의 밴드",
                                              "duration_ms": 1})

    async def scenario():
        await engine.scheduler.run(asyncio.Event(), max_segments=1)

    asyncio.run(scenario())
    assert [anchor for anchor, _ in engine.scheduler._songs] == ["track:1"]


def test_song_that_did_not_air_is_not_a_boundary(tmp_path):
    """곡 소개를 LLM이 거부하면 곡도 나가지 않는다 — 그 곡을 경계로 세면 받을 수 있는 글을 버린다."""
    scheduler, _ = _watched(tmp_path)
    now = time.time()
    song_a = _intro(scheduler)
    scheduler.timeline.append("seg_a", song_a.anchor, 10_000, now - 400, track_ref="yt:abc", track_ms=200_000)
    refused = _intro(scheduler, track_ref="yt:def")
    assert len(scheduler._songs) == 2

    class Refuses:
        async def run(self, job):
            return None

    scheduler.pipeline = Refuses()

    async def scenario():
        await scheduler._generate(refused, scheduler._reserve())

    asyncio.run(scenario())
    assert [anchor for anchor, _ in scheduler._songs] == [song_a.anchor.id] and scheduler._chat_since() is None


def test_dummy_song_is_not_a_boundary(tmp_path):
    scheduler, _ = _watched(tmp_path)
    _intro(scheduler, dummy=True)
    _intro(scheduler, dummy=True)
    assert scheduler._songs == []


# ── 온 순서대로 ───────────────────────────────────────────────────────

def test_arrival_order_picks_the_oldest_first():
    selector = QuoteSelector(ARRIVAL, flood_threshold=8, max_quote_chars=60, violates=lambda _body: None)
    chats = [_chat("저는 호빵파예요", "second", at=110.0), _chat("퇴근길에 붕어빵 샀어요", "first", at=100.0),
             _chat("귤 까먹는 중이에요", "third", at=120.0)]
    picked = selector.select(chats, limit=2, arrivals=3, last_requester=None, topic_words=frozenset({"호빵파"})).picked
    assert [c.request_id for c in picked] == ["first", "second"], "주제 낱말이 겹치는지도, 최근인지도 보지 않는다"


def test_ordinary_room_reads_chats_in_the_order_they_came(tmp_path):
    scheduler, _ = _asking(tmp_path)
    assert scheduler.selector.criterion == ARRIVAL
    experiment, _ = _engine(tmp_path / "exp", experiment={"selector": "relevance"})
    assert experiment.scheduler.selector.criterion == "relevance", "실험용 방은 조건이 정한다"


# ── 긴 곡 앞에서 던진 질문 ────────────────────────────────────────────

def test_question_asked_before_a_long_song_is_still_open_when_the_song_ends(tmp_path):
    """질문을 만든 때부터 세면 5분짜리 곡에서는 곡이 끝나기 전에 접힌다 — 답이 와 있어도 받는 멘트가 없었다."""
    scheduler, _ = _asking(tmp_path)
    now = time.time()
    open_sec = scheduler.chat_rules.question_open_sec
    anchor = scheduler.timeline.new_anchor("track:9", "track", [])
    # 질문은 open_sec + 40초 전에 만들었고, 곡은 10초 뒤에 끝난다
    scheduler.timeline.append("seg_q", anchor, 20_000, now - open_sec - 30, track_ref="yt:long", track_ms=320_000)
    asked = Asked("seg_q", QUESTION, now - open_sec - 40, anchor.id, "topic_talk")
    assert not scheduler._question_closed(asked, now)
    scheduler._asked = asked
    material = Material()
    scheduler._attach_asked(material)
    assert material.extra["asked"] == QUESTION
    end = scheduler.timeline.track_end(anchor.id)
    assert not scheduler._question_closed(asked, end + open_sec - 1)
    assert scheduler._question_closed(asked, end + open_sec + 1), "곡이 끝난 뒤로 question_open_sec이 지나면 접는다"


# ── 묻기로 하지 않은 곡 소개와 엔딩 곡 ────────────────────────────────

def test_song_intro_asks_only_when_the_engine_will_take_the_answer():
    """말투에 "청취자에게 물어본다"가 적힌 DJ는 곡 소개마다 "곡 끝나고 알려줘"라고 했다 — 엔진은 그 질문을 모른다."""
    for track in (dict(TRACK), dict(TRACK, dj_pick=True, pick_why="겨울밤에 어울려서"),
                  dict(TRACK, requester_nickname="밤샘러")):
        user = build_prompt("music_intro", Material(topic="겨울 간식", track=track), PROFILE).user
        assert INTRO_NO_ASK_RULE in user and ASK_RULE not in user
    asking = build_prompt("music_intro", Material(topic="겨울 간식", track=dict(TRACK), extra={"ask": True}), PROFILE).user
    assert ASK_RULE in asking and INTRO_NO_ASK_RULE not in asking



def test_closing_song_intro_does_not_ask_for_chat():
    """엔딩 곡 뒤에는 멘트가 없다 — 감상을 채팅으로 보내 달라고 해도 받을 자리가 없다."""
    for track in (dict(TRACK), dict(TRACK, requester_nickname="밤샘러"), None):
        user = build_prompt("closing_farewell", Material(track=track), PROFILE).user
        assert CLOSING_NO_ASK_RULE in user
    assert "질문하지 않고" in CLOSING_NO_ASK_RULE and "채팅이나 곡 감상을 보내 달라고 하지 않으며" in CLOSING_NO_ASK_RULE
