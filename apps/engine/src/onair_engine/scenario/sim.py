"""TTS와 백엔드 송출 흉내 — 엔진은 그대로 두고 바깥만 바꿔 끼운다.

가짜 백엔드는 실제 백엔드(apps/backend/app/streaming/hls.py)가 엔진에 돌려주는 신호만 흉내 낸다.
- 세그먼트를 받은 순서대로 실제 길이만큼 "재생"한다. 곡 소개 멘트 뒤에는 그 곡을 곡 길이만큼 튼다
- 재생을 시작하면 PUBLISHED(송출 이력)와 segment.started(방송 지연을 더한 시각)를 보낸다
- 남은 분량(backpressure)을 상태가 바뀔 때나 10초마다 보낸다
- 다음 곡(track.queued)을 미리 알려 주고, 신청곡이 오면 다음 곡으로 올린다
- 테스트 화면의 버튼(코너 변경, 페르소나 전환, 형식 전환)을 누르면 아직 내보내지 않은 멘트를 버리고 엔진에 알린다
- 투표(vote.open)를 받으면 기준 세그먼트의 재생 시작에 창을 열고, 닫힐 때 가짜 표를 세어 vote.result를 보낸다
- 곡 넘기기(#405): track.skip을 보내고, 곡 뒤 멘트가 대기열에 오면(정해 둔 시간 안에 안 오면 그냥) 곡을 끊는다
Redis·HLS·플레이어 지연은 흉내 내지 않는다.
"""
from __future__ import annotations

import asyncio
import random
import time
import wave
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from ..domain import SegmentSubmission
from ..pipeline.llm import DummyLlmClient
from .spec import SimSpec, TrackSpec

_BACKPRESSURE_POLL_SEC = 2.0
_BACKPRESSURE_REPEAT_SEC = 10.0  # 백엔드와 같다 — 상태가 같아도 이 간격으로 다시 보낸다
_SKIP_CLOSE_SEC = 30.0  # 곡이 끝나기 이만큼 전부터는 넘기기를 받지 않는다 (백엔드 skips.CLOSE_BEFORE_SEC)


class SimTts:
    """글자 수에 비례한 길이의 무음 wav. 지연은 Gemini 실측에 맞춘 식으로 낸다.

    파일 크기를 줄이려고 1kHz 8비트로 쓴다 — 길이만 맞으면 된다 (방송 시간 계산은 파일 길이를 잰다).
    """

    file_ext = ".wav"
    cache_namespace = "sim"
    RATE = 1000

    def __init__(self, sim: SimSpec, rng: random.Random):
        self.sim = sim
        self._rng = rng
        self.latencies: list[float] = []

    async def synthesize(self, text: str, out_path: Path) -> int:
        audio_sec = max(1.0, len(text) / self.sim.tts_chars_per_sec)
        jitter = self._rng.uniform(1 - self.sim.tts_jitter, 1 + self.sim.tts_jitter)
        latency = (self.sim.tts_latency_base_sec + self.sim.tts_latency_per_audio_sec * audio_sec) * jitter
        self.latencies.append(latency)
        await asyncio.sleep(latency)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(1)
            w.setframerate(self.RATE)
            w.writeframes(b"\x80" * int(self.RATE * audio_sec))
        return int(audio_sec * 1000)


def tune_dummy_llm(llm: object, sim: SimSpec, seed: int) -> list[float] | None:
    """엔진이 만든 더미 LLM에 실측에 맞춘 지연과 인용 누락을 넣는다. 실제 LLM이면 건드리지 않는다.

    더미 대본의 문장 고르기도 seed로 고정한다 — 같은 seed의 회차끼리 짝지어 비교하기 위해서다.
    돌려주는 목록에는 호출마다 낸 지연이 쌓인다.
    """
    if not isinstance(llm, DummyLlmClient):
        return None
    delays: list[float] = []
    rng = random.Random(seed * 15485863)

    def delay() -> float:
        delays.append(sim.llm_latency_sec * rng.uniform(1 - sim.llm_jitter, 1 + sim.llm_jitter))
        return delays[-1]

    llm.delay_sec = delay
    llm.quote_miss_rate = sim.llm_quote_miss_rate
    llm._rng = random.Random(seed * 32452843)
    return delays


class LoopLag:
    """실행기 이벤트 루프의 지연을 잰다 — 회차를 한 프로세스에서 동시에 돌리는 값이다.

    엔진의 인용 창·버퍼 판단·TTS 흉내는 모두 타이머로 돈다. 동시에 도는 회차가 많아 루프가 밀리면
    타이머가 늦게 깨어나고, 그만큼 생성 시간과 반영 시간이 길게 재진다. 그런 실행은 비교에 쓰면 안 된다.
    """

    INTERVAL_SEC = 0.5

    def __init__(self) -> None:
        self.samples_ms: list[float] = []

    async def watch(self, finished: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        while not finished.is_set():
            before = loop.time()
            await asyncio.sleep(self.INTERVAL_SEC)
            self.samples_ms.append(max(0.0, loop.time() - before - self.INTERVAL_SEC) * 1000)

    def percentile(self, pct: int) -> float | None:
        if not self.samples_ms:
            return None
        ordered = sorted(self.samples_ms)
        return round(ordered[max(0, -(-pct * len(ordered) // 100) - 1)], 1)


@dataclass
class Played:
    """송출 기록 한 줄 — 대본(transcript)의 원자료. at은 방송 시작 기준 초."""

    at: float
    kind: str  # speech | music | silence | input
    sec: float
    segment_id: str | None = None
    corner_type: str | None = None
    script: str | None = None
    text: str | None = None  # 곡 제목, 입력 내용
    audio_ref: str | None = None


@dataclass
class SimBackend:
    sim: SimSpec
    tracks: list[TrackSpec]
    rng: random.Random
    engine: object = None  # StationEngine — 엔진을 만든 뒤 넣는다
    audience: object = None  # 가상 청취자들(listeners.Audience) — 있으면 재생을 시작할 때마다 알린다
    played: list[Played] = field(default_factory=list)
    states: list[tuple[float, str, str]] = field(default_factory=list)
    stations: list[tuple[float, str, dict]] = field(default_factory=list)

    def __post_init__(self):
        self.started = asyncio.Event()  # station.started를 받았다
        self.finished = asyncio.Event()  # 엔진이 끝났다 — 실행기가 켠다
        self._cursor = 0.0  # 기록한 송출이 끝나는 시각 (방송 시작 기준 초)
        self.started_at: float | None = None
        self._queue: deque[SegmentSubmission] = deque()
        self._arrived = asyncio.Event()
        self._playlist = deque(self.tracks)
        self._by_ref: dict[str, TrackSpec] = {}
        self._queued_ref: str | None = None
        self._queued_request: dict | None = None  # 다음 곡이 신청곡이면 그 신청
        self._requests: list[dict] = []  # 다음 곡 자리에서 밀린 신청곡
        self._ref_requests: dict[str, dict] = {}  # 곡 ref → 신청 (소개가 버려진 신청곡을 다시 알릴 때)
        self._next_ref = 0
        self._current_end = 0.0  # 지금 재생 중인 것이 끝나는 시각(time.time 기준)
        self._last_pressure: tuple[str, float] | None = None
        self._payloads: dict[str, dict] = {}  # 곡 ref → 엔진에 알린 track.queued
        self.skips: list[dict] = []  # 코너 변경 기록 — 버튼부터 새 코너 첫 멘트의 제출·재생까지
        self.persona_switches: list[dict] = []  # 페르소나 전환 기록 — 버튼부터 새 DJ 첫 멘트의 제출·재생까지
        self.format_switches: list[dict] = []  # 형식 전환 기록 — 버튼부터 새 형식 첫 멘트의 제출·재생까지
        self.votes: list[dict] = []  # 투표 기록 — 받은 vote.open과 창을 연·닫은 시각, 보낸 결과
        self._vote_tasks: set[asyncio.Task] = set()
        # DJ 선곡 (#295) — 받은 제안과, 찾아서 대기열에 넣어 둔 곡
        self.suggests: list[dict] = []
        self._dj_picks: deque[dict] = deque()  # {"track", "suggest_id", "candidate"}
        self._queued_pick: dict | None = None  # 다음 곡이 DJ 선곡이면 그 곡
        self._dj_refs: set[str] = set()
        self.dj_songs = 0  # 재생을 시작한 DJ 선곡 수
        # 곡 넘기기 (#405) — 지금 나오는 곡과, 넘기기 기록(버튼부터 곡을 끊기까지, 끊은 뒤의 무음)
        self._song: dict | None = None
        self.song_skips: list[dict] = []

    @property
    def engine_done(self) -> bool:
        """엔진이 끝나 계측이 닫혔다 — 그 뒤로는 엔진에 알리지 않는다."""
        return self.finished.is_set()

    # ── Transport ────────────────────────────────────────────────────
    async def publish_segment(self, sub: SegmentSubmission) -> None:
        self._queue.append(sub)
        self._arrived.set()
        skip = self.skips[-1] if self.skips else None
        if skip and skip["segment_id"] is None and sub.corner_type == skip["corner"]:
            skip["segment_id"] = sub.id  # 고른 코너의 첫 세그먼트 (콜 문구일 수 있다)
            skip["submit_sec"] = round(self.now() - skip["at"], 1)
        switch = self.persona_switches[-1] if self.persona_switches else None
        # 엔진이 페르소나를 바꾼 뒤에 낸 첫 세그먼트 — 그 전에 만들던 것은 엔진이 버린다
        if (switch and switch["accepted"] and switch["segment_id"] is None
                and self.engine.config.persona_id == switch["persona_id"]):
            switch["segment_id"] = sub.id
            switch["submit_sec"] = round(self.now() - switch["at"], 1)
        change = self.format_switches[-1] if self.format_switches else None
        # 엔진이 형식을 바꾼 뒤에 낸 첫 세그먼트
        if (change and change["accepted"] and change["segment_id"] is None
                and getattr(self.engine.scheduler, "format_switches", 0) > change["applied_before"]):
            change["segment_id"] = sub.id
            change["corner"] = sub.corner_type
            change["submit_sec"] = round(self.now() - change["at"], 1)
        if sub.music_ref and sub.music_ref == self._queued_ref:
            self._queued_ref = self._queued_request = self._queued_pick = None
            self.queue_next_track()  # 소개할 곡을 엔진이 가져갔다 — 백엔드가 다음 곡을 미리 알린다
        elif sub.music_ref in self._by_ref:
            self._forget_displaced(sub.music_ref)

    async def notify_request_state(self, request_id: str, state, detail: dict | None = None) -> None:
        self.states.append((self.now(), request_id, str(state)))

    async def notify_station(self, event_type: str, payload: dict) -> None:
        self.stations.append((self.now(), event_type, payload))
        if event_type == "station.started":
            self.started_at = time.time()
            self.started.set()
        elif event_type == "vote.open":  # 기준 세그먼트의 재생이 시작될 때 연다 (계약 10.8절)
            self.votes.append({**payload, "at": round(self.now(), 1), "opened_at": None, "closed_at": None,
                               "counts": None, "discarded": False})
        elif event_type == "track.suggest":  # DJ가 곡 후보를 냈다 — 찾아서 대기열에 넣는다 (계약 3.4절)
            record = {**payload, "at": round(self.now(), 1), "result": None, "queued_at": None}
            self.suggests.append(record)
            task = asyncio.create_task(self._resolve_pick(record))
            self._vote_tasks.add(task)
            task.add_done_callback(self._vote_tasks.discard)

    async def _resolve_pick(self, record: dict) -> None:
        """제안된 후보를 찾아 대기열에 넣는다. 실제 백엔드처럼 플레이리스트가 있으면 받지 않는다."""
        if self._playlist:
            record["result"] = "not_needed"
            self.engine.on_track_suggest_failed({"suggest_id": record["suggest_id"], "reason": "not_needed"})
            return
        await asyncio.sleep(self.sim.pick_latency_sec)
        if self.engine_done:
            return
        candidates = record.get("candidates") or []
        if not candidates or self.rng.random() < self.sim.pick_miss_rate:
            record["result"] = "not_found"
            self.engine.on_track_suggest_failed({"suggest_id": record["suggest_id"], "reason": "not_found"})
            return
        first = candidates[0]
        record["result"], record["queued_at"] = "queued", round(self.now(), 1)
        self._dj_picks.append({
            "track": TrackSpec(title=first["title"], artist=first.get("artist") or "알 수 없는 아티스트",
                               sec=self.sim.pick_song_sec),
            "suggest_id": record["suggest_id"], "candidate": 0})
        if self._queued_ref is None:
            self.queue_next_track()

    # ── 곡 ───────────────────────────────────────────────────────────
    def queue_next_track(self, request: dict | None = None) -> None:
        """다음 곡을 엔진에 알린다. request는 신청곡 (TrackSpec, request_id, nickname).

        실제 백엔드(streaming/tracks.py)처럼 새 신청곡이 다음 곡이 되고, 밀린 신청곡은 남아 최근 것부터 나간다.
        """
        if request is None and self._requests:
            request = self._requests.pop()
        pick = None
        if request is not None:
            track = request["track"]
            self._put_back_queued()
        elif self._playlist:
            track = self._playlist.popleft()
            self._playlist.append(track)
        elif self._dj_picks:  # 신청곡 > 플레이리스트 > DJ 선곡
            pick = self._dj_picks.popleft()
            track = pick["track"]
        else:  # 틀 곡이 없다 — 엔진에 알리지 않는다. DJ 선곡이 켜져 있으면 엔진이 곡을 제안한다
            self._queued_ref = self._queued_request = self._queued_pick = None
            return
        self._next_ref += 1
        ref = f"sim:{self._next_ref}"
        self._by_ref[ref] = track
        self._queued_ref = ref
        self._queued_request = request
        self._queued_pick = pick
        if request is not None:
            self._ref_requests[ref] = request
        payload = {"track": {"track_ref": ref, "title": track.title, "artist": track.artist,
                             "duration_ms": int(track.sec * 1000)}}
        if request is not None:
            payload.update(source="request", request_id=request["request_id"],
                           nickname=request.get("nickname"))
        elif pick is not None:
            self._dj_refs.add(ref)
            payload.update(source="dj", suggest_id=pick["suggest_id"], candidate=pick["candidate"])
        self._payloads[ref] = payload
        self.engine.on_track_queued(payload)

    def _put_back_queued(self) -> None:
        """알려 둔 다음 곡을 다음 차례로 돌린다 — 신청곡은 밀린 신청으로, 플레이리스트 곡은 순서의 맨 앞으로."""
        if self._queued_request is not None:
            self._requests.append(self._queued_request)
        elif self._queued_pick is not None:
            self._dj_picks.appendleft(self._queued_pick)
        elif self._queued_ref is not None and self._playlist:
            self._playlist.rotate(1)  # queue_next_track이 맨 뒤로 보낸 곡이다

    def _forget_displaced(self, ref: str) -> None:
        """밀려난 곡의 소개가 왔다 — 엔진이 그 곡의 소개를 이미 만들고 있었다. 곡은 그대로 나가므로 다시 틀지 않는다."""
        request = self._ref_requests.get(ref)
        if request is not None:
            if request in self._requests:
                self._requests.remove(request)
        elif self._playlist and self._playlist[0] is self._by_ref[ref]:
            self._playlist.rotate(-1)

    # ── 코너 변경 ────────────────────────────────────────────────────
    async def skip_corner(self, corner: str, control_id: str | None = None) -> None:
        """테스트 화면의 코너 버튼 — 실제 백엔드(apps/backend/app/test_controls.py)가 하는 일을 흉내 낸다.

        아직 내보내지 않은 멘트를 버리고(segment.discarded) corner.skip을 보낸다.
        """
        record = {"id": control_id, "corner": corner, "at": round(self.now(), 1),
                  "segment_id": None, "submit_sec": None, "play_sec": None}
        self.skips.append(record)
        await self._discard_unsent(record)
        self.engine.on_corner_skip({"corner": corner})

    async def switch_persona(self, persona: dict, control_id: str | None = None) -> None:
        """테스트 화면의 페르소나 버튼 — 아직 내보내지 않은 멘트를 버리고 station.persona_changed를 보낸다.

        persona는 station.created의 persona와 같은 구조다. 엔진이 받아들였는지(accepted)도 기록한다.
        """
        record = {"id": control_id, "persona_id": persona.get("persona_id"), "dj_name": persona.get("dj_name"),
                  "at": round(self.now(), 1), "accepted": None,
                  "segment_id": None, "submit_sec": None, "play_sec": None}
        self.persona_switches.append(record)
        await self._discard_unsent(record)
        record["accepted"] = await self.engine.on_persona_changed({"persona": persona})

    async def switch_format(self, options: dict, control_id: str | None = None) -> None:
        """테스트 화면의 스테이션 버튼 — 아직 내보내지 않은 멘트를 버리고 station.format_changed를 보낸다.

        options는 {format, corners?, news_sections?}다. 실제 백엔드는 토크로 바뀌면 아직 보내지 않은 게시판
        사연도 보내는데, 여기서는 사연을 방송 시작 때(또는 적어 둔 시각에) 형식과 상관없이 보낸다.
        """
        record = {"id": control_id, "format": options["format"], "at": round(self.now(), 1), "accepted": None,
                  "applied_before": getattr(self.engine.scheduler, "format_switches", 0),
                  "segment_id": None, "corner": None, "submit_sec": None, "play_sec": None}
        self.format_switches.append(record)
        await self._discard_unsent(record)
        record["accepted"] = self.engine.on_format_changed(options)

    async def _discard_unsent(self, record: dict) -> None:
        """송출기가 아직 손대지 않은 멘트를 대기열에서 버리고 segment.discarded를 보낸다 (test_controls.py의 discard_and_send).

        재생 중인 것과 미리 인코딩해 둔 분량(buffer_low_sec)은 그대로 나간다 — 곡이 나가는 중이면 곡이 끝나야 바뀐다.
        버려진 곡 소개의 곡은 다음 곡으로 다시 알린다 (계약 3.2절 — 백엔드가 그 곡의 예약을 풀어야 한다).
        record에는 버린 멘트 수와 그대로 나가는 분량을 적는다.
        """
        ahead = max(0.0, self._current_end - time.time())
        kept: deque[SegmentSubmission] = deque()
        discarded: list[SegmentSubmission] = []
        for sub in self._queue:
            if ahead < self.sim.buffer_low_sec:
                kept.append(sub)
                ahead += sub.duration_ms / 1000 + (self._track_sec(sub) or 0)
            else:
                discarded.append(sub)
        self._queue = kept
        record.update(discarded=len(discarded), ahead_sec=round(ahead, 1))
        gone = {s.id for s in discarded}
        for vote in self.votes:  # 기준 세그먼트가 버려진 투표는 열지 않는다
            if vote["opened_at"] is None and vote["segment_id"] in gone:
                vote["discarded"] = True
        if discarded:
            await self.engine.on_segments_discarded({"segment_ids": [s.id for s in discarded]})
        intro = next((s for s in discarded if s.music_ref in self._payloads), None)
        if intro is not None:
            self._put_back_queued()  # 그 뒤에 알린 곡은 다음 차례로 돌린다 — 신청곡이면 신청을 잃지 않는다
            self._queued_ref = intro.music_ref
            self._queued_request = self._ref_requests.get(intro.music_ref)
            self.engine.on_track_queued(self._payloads[intro.music_ref])

    # ── 재생 ─────────────────────────────────────────────────────────
    def now(self) -> float:
        """방송 시작 기준 초 — 시작 전이면 음수가 아니라 0."""
        return max(0.0, time.time() - self.started_at) if self.started_at else 0.0

    def remaining_sec(self) -> float:
        """백엔드가 재는 남은 분량 — 재생 중인 것의 남은 길이 + 대기열(소개된 곡 포함)."""
        queued = sum(s.duration_ms / 1000 + (self._track_sec(s) or 0) for s in self._queue)
        return max(0.0, self._current_end - time.time()) + queued

    def _track_sec(self, sub: SegmentSubmission) -> float | None:
        track = self._by_ref.get(sub.music_ref) if sub.music_ref else None
        return track.sec if track else None

    async def play(self, engine_finished: asyncio.Event) -> None:
        """대기열을 실시간으로 재생한다. 엔진이 끝나고 대기열이 비면 멈춘다."""
        await self.started.wait()
        gap_from: float | None = None
        first = True
        while True:
            if not self._queue:
                if engine_finished.is_set():
                    break
                if not first and gap_from is None:
                    gap_from = time.time()  # 첫 세그먼트 전 준비 시간은 무음으로 세지 않는다
                self._arrived.clear()
                await self._wait_any(self._arrived, engine_finished)
                continue
            if gap_from is not None:
                self.played.append(Played(gap_from - self.started_at, "silence", time.time() - gap_from))
                gap_from = None
            first = False
            sub = self._queue.popleft()
            await self._play_segment(sub)

    async def _play_segment(self, sub: SegmentSubmission) -> None:
        sec = sub.duration_ms / 1000
        # 대본은 PUBLISHED를 보내기 전에 본다 — 엔진이 송출 이력으로 옮기며 지운다
        script = self.engine.scheduler.pipeline._pending_air.get(sub.id)
        self.played.append(Played(self._at(), "speech", sec, sub.id, sub.corner_type, script,
                                  audio_ref=sub.audio_ref))
        self._current_end = time.time() + sec
        if self.audience is not None:
            refs = sub.input_refs or ([sub.request_ref] if sub.request_ref else [])
            self.audience.on_play("speech", script, sec, tuple(refs))
        for record in (*self.skips, *self.persona_switches, *self.format_switches):
            if record["segment_id"] == sub.id:
                record["play_sec"] = round(self.now() - record["at"], 1)
        for vote in self.votes:
            if vote["segment_id"] == sub.id and vote["opened_at"] is None and not vote["discarded"]:
                # 창은 청취자가 그 멘트를 듣기 시작할 때 연다 — segment.started의 started_at과 같은 시각이다
                vote["opened_at"] = round(self.now() + self.sim.broadcast_delay_sec, 1)
                self.played.append(Played(self._at() + self.sim.broadcast_delay_sec, "input", 0,
                                          text=f"투표 열림 {vote['vote_id']}: {' / '.join(vote['options'])}"))
                task = asyncio.create_task(self._close_vote(vote))
                self._vote_tasks.add(task)
                task.add_done_callback(self._vote_tasks.discard)
        if not self.engine_done:
            self.engine.on_segment_published(sub.id, time.time())
            self.engine.on_segment_started(sub.id, time.time() + self.sim.broadcast_delay_sec)
        await self._advance(sec)
        track_sec = self._track_sec(sub)
        if track_sec:
            track = self._by_ref[sub.music_ref]
            self.played.append(Played(self._at(), "music", track_sec, sub.id, sub.corner_type,
                                      text=f"{track.title} - {track.artist}"))
            self._current_end = time.time() + track_sec
            if sub.music_ref in self._dj_refs:
                self.dj_songs += 1
            if self.audience is not None:
                self.audience.on_play("song", f"{track.title} - {track.artist}", track_sec)
            if not self.engine_done:
                self.engine.on_track_started({"track_ref": sub.music_ref,
                                              "started_at": time.time() + self.sim.broadcast_delay_sec})
            record = self.played[-1]
            song = self._song = {"ref": sub.music_ref, "title": record.text, "start": time.time(),
                                 "end": time.time() + track_sec, "cut": asyncio.Event()}
            heard = await self._advance(track_sec, song["cut"])
            if song["cut"].is_set():  # 청취자 투표로 넘겼다 — 나간 만큼만 곡으로 적는다
                record.sec = heard
                self._current_end = time.time()
            self._song = None

    async def _close_vote(self, vote: dict) -> None:
        """창이 닫히면 표를 세어 vote.result를 보낸다. 표는 청취자마다 한쪽을 고른 것으로 흉내 낸다."""
        await self._wait_any(self.finished, timeout=self.sim.broadcast_delay_sec + vote["window_sec"])
        first, second = vote["options"]
        lean = self.rng.uniform(0.25, 0.75)  # 투표마다 쏠림이 다르다
        ayes = sum(self.rng.random() < lean for _ in range(self.sim.vote_people))
        vote["counts"] = {first: ayes, second: self.sim.vote_people - ayes}
        vote["closed_at"] = round(self.now(), 1)
        if self.sim.vote_result_delay_sec:
            await self._wait_any(self.finished, timeout=self.sim.vote_result_delay_sec)
        if self.engine_done:
            return
        self.played.append(Played(self._at(), "input", 0, text=(
            f"투표 닫힘 {vote['vote_id']}: {first} {ayes} / {second} {self.sim.vote_people - ayes}")))
        self.engine.on_vote_result({"vote_id": vote["vote_id"], "counts": vote["counts"],
                                    "total": self.sim.vote_people})

    async def skip_song(self, control_id: str | None = None, tell_engine: bool = True) -> None:
        """청취자 투표로 지금 나오는 곡을 넘긴다 — 실제 백엔드(apps/backend/app/skips.py)가 하는 일을 흉내 낸다.

        track.skip을 보내고, 곡이 아닌 멘트가 대기열에 오면 곡을 끊는다. skip_wait_sec 안에 오지 않으면 그냥 끊는다.
        tell_engine이 거짓이면 track.skip을 모르는 엔진처럼 알리지 않는다(비교용).
        """
        record = {"id": control_id, "at": None, "track": None, "told": tell_engine,
                  "result": None, "waited_sec": None, "rest_sec": None, "cut_at": None, "silence_after_sec": None}
        self.song_skips.append(record)
        while True:  # 표를 받는 구간 — 곡이 시작하고 skip_after_sec 뒤부터 끝나기 30초 전까지
            song = self._song
            if (song is not None and not song["cut"].is_set() and song["end"] - time.time() > _SKIP_CLOSE_SEC
                    and time.time() - song["start"] >= self.sim.skip_after_sec):
                break
            if self.finished.is_set():
                record["result"] = "no_song"
                return
            await self._wait_any(self.finished, timeout=0.5)
        record["at"] = round(self.now(), 1)
        record["track"] = song["title"]
        told = "" if tell_engine else " (엔진에 알리지 않음)"
        self.played.append(Played(self.now(), "input", 0, text=f"조작 {control_id}: 곡 넘기기 투표 통과{told}"))
        pressed = time.time()
        if tell_engine and not self.engine_done:
            self.engine.on_track_skip({"track_ref": song["ref"]})
        deadline = pressed + self.sim.skip_wait_sec
        result = "timeout"
        while time.time() < deadline and self._song is song:
            if self._queue:  # 곡 뒤에 나갈 멘트가 왔다 (곡 소개도 멘트로 시작한다)
                result = "talk_ready"
                break
            self._arrived.clear()
            await self._wait_any(self._arrived, self.finished, timeout=deadline - time.time())
        if self._song is not song:  # 그새 곡이 끝났다
            record["result"] = "ended"
            return
        record.update(result=result, waited_sec=round(time.time() - pressed, 1),
                      rest_sec=round(song["end"] - time.time(), 1), cut_at=round(self.now(), 1))
        self.played.append(Played(self.now(), "input", 0, text=f"곡 끊김 ({record['rest_sec']:.0f}초 남기고)"))
        song["cut"].set()

    def skip_report(self) -> list[dict]:
        """넘기기 기록에 끊은 뒤의 무음을 붙인다 — 끊은 순간에 다음 멘트가 없었으면 그 무음이다."""
        for record in self.song_skips:
            if record["cut_at"] is not None:
                record["silence_after_sec"] = round(sum(
                    p.sec for p in self.played if p.kind == "silence" and abs(p.at - record["cut_at"]) < 1.0), 1)
        return self.song_skips

    def _at(self) -> float:
        """기록할 송출 시각. 엔진이 끝난 뒤에는 기다리지 않으므로 앞 송출이 끝나는 시각을 쓴다."""
        return max(self.now(), self._cursor)

    async def _advance(self, sec: float, cut: asyncio.Event | None = None) -> float:
        """sec만큼 재생하고 실제로 나간 초를 돌려준다. 엔진이 끝나면 남은 대기열은 기다리지 않고 기록만 한다 —
        더 이상 엔진에 알릴 것이 없고, 마지막 곡을 실제로 3~4분 기다릴 이유가 없다. cut이 켜지면 거기서 멈춘다."""
        start = self._at()
        self._cursor = start + sec
        if self.engine_done:
            return sec
        began = time.time()
        await self._wait_any(self.finished, *((cut,) if cut is not None else ()), timeout=sec)
        if cut is not None and cut.is_set():
            heard = min(sec, time.time() - began)
            self._cursor = start + heard
            return heard
        return sec

    async def report_backpressure(self, engine_finished: asyncio.Event) -> None:
        await self.started.wait()
        while not engine_finished.is_set():
            total = self.remaining_sec()
            severity = "critical" if total <= 0 else "low" if total < self.sim.buffer_low_sec else "normal"
            now = time.time()
            if (self._last_pressure is None or self._last_pressure[0] != severity
                    or now - self._last_pressure[1] >= _BACKPRESSURE_REPEAT_SEC):
                self.engine.report_backpressure({"d_total_ms": int(total * 1000), "severity": severity}, at=now)
                self._last_pressure = (severity, now)
            await self._wait_any(engine_finished, timeout=_BACKPRESSURE_POLL_SEC)

    @staticmethod
    async def _wait_any(*events: asyncio.Event, timeout: float | None = None) -> None:
        waiters = [asyncio.create_task(e.wait()) for e in events]
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()
