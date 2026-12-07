"""EngineManager — 다중 스테이션 수명주기 (설계 문서 3장, 확인 9 결정).

다중 스테이션 동시 운영은 검증 필수 범위다. 로컬 실행(run_local)은 설정 파일의 방 하나를 띄우고,
운영(serve)은 engine:control의 station.created마다 방을 하나씩 띄운다 (계약 3.3절).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Protocol

from pydantic import ValidationError

from .domain import StationConfig
from .engine import EngineSettings, StationEngine, StationRejected, profile_from
from .pipeline.tts import VOICE_LISTERS
from .transport import Transport, make_transport

try:
    from onair_schema import StationCreated, error_detail
except ImportError as exc:  # 공용 패키지 — 엔진 의존성 설치와 별도로 깔아야 한다
    raise ImportError("onair_schema가 필요합니다: pip install -e ../../packages/onair_schema "
                      "(apps/engine 기준)") from exc

logger = logging.getLogger(__name__)

EVENT_RETRY_SEC = 3.0


class ControlChannel(Protocol):
    def events(self) -> AsyncIterator[dict]: ...


def config_from_created(station_id: str, created: StationCreated, raw: dict) -> StationConfig:
    """검증된 station.created → 엔진 내부 설정. persona의 표현 층만 프롬프트용 프로필로 옮긴다.

    policy(v1)는 받기만 하고 쓰지 않는다 — 편성은 형식·코너·참여 강도가 정한다 (계약 v2 10.2절).
    """
    p = created.persona
    return StationConfig(
        station_id=station_id,
        profile=profile_from(p),
        broadcast_minutes=created.broadcast_minutes,
        format=created.format,
        corners=created.talk_corners() if created.format == "talk" else None,
        news_sections=created.sections() if created.format == "news" else None,
        intensity=created.intensity,
        persona_id=p.persona_id,
        voice=p.voice,
        topic=created.topic,
        music_taste=[str(genre) for genre in p.music_taste],
        first_song=created.first_song.model_dump() if created.first_song else None,
        snapshot=raw,
        experiment=created.experiment.model_dump() if created.experiment else None,
    )


class EngineManager:
    def __init__(self, settings: EngineSettings,
                 transport_factory: Callable[[str], Transport] | None = None,
                 voice_catalog: Callable[[], Iterable[str]] | None = None):
        """voice_catalog: TTS 제공자의 보이스 ID 목록. None이면 gemini·cartesia일 때만 API로 조회하고,
        다른 제공자(로컬 테스트용 dummy·edge·google)는 보이스를 검사하지 않는다."""
        self.settings = settings
        self._transport_factory = transport_factory or self._make_transport
        if voice_catalog is None and settings.tts in VOICE_LISTERS:
            lister = VOICE_LISTERS[settings.tts]
            voice_catalog = lambda: [v["id"] for v in lister()]
        self._voice_catalog = voice_catalog
        self._voice_ids: set[str] | None = None
        self._stations: dict[str, StationEngine] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._event_tasks: dict[str, asyncio.Task] = {}

    @property
    def stations(self) -> dict[str, StationEngine]:
        return dict(self._stations)

    @property
    def checks_voice(self) -> bool:
        """보이스 목록을 검사하는가 — gemini·cartesia면 예, 로컬 테스트용 제공자면 아니오."""
        return self._voice_catalog is not None

    def _make_transport(self, station_id: str) -> Transport:
        return make_transport(
            self.settings.transport_kind,
            base_url=self.settings.transport_base_url,
            token=self.settings.transport_token,
            redis_url=self.settings.transport_redis_url,
            contract_version=self.settings.contract_version,
            station_id=station_id,
        )

    async def start_station(self, config: StationConfig,
                            max_segments: int | None = None) -> StationEngine:
        """방 하나를 띄운다. 준비가 안 되면(키·보이스) StationRejected — 방송 태스크는 만들지 않는다."""
        if config.station_id in self._stations:
            raise ValueError(f"station already running: {config.station_id}")
        transport = self._transport_factory(config.station_id)
        try:
            engine = StationEngine(config, self.settings, transport)
        except Exception:
            await _close(transport)
            raise
        self._stations[config.station_id] = engine
        self._tasks[config.station_id] = asyncio.create_task(
            self._run_station(engine, max_segments)
        )
        self._event_tasks[config.station_id] = asyncio.create_task(self._consume_events(engine))
        return engine

    async def close_station(self, station_id: str) -> None:
        engine = self._stations.get(station_id)
        if engine is None:
            return
        engine.stop()
        await self._tasks[station_id]

    async def close_all(self) -> None:
        await asyncio.gather(*(self.close_station(sid) for sid in list(self._stations)))

    async def _run_station(self, engine: StationEngine, max_segments: int | None) -> None:
        """방송이 어떻게 끝나든(정상 종료·station.closed·시작 실패) 방을 정리한다."""
        station_id = engine.config.station_id
        try:
            await engine.run(max_segments=max_segments)
        except StationRejected as exc:  # station.rejected는 engine.run이 이미 보냈다
            logger.warning("STATION_REJECTED %s %s", station_id, exc)
        except Exception:
            logger.exception("STATION_FAILED %s", station_id)
        finally:
            self._stations.pop(station_id, None)
            self._tasks.pop(station_id, None)
            await self._release(station_id, engine)

    # ── 운영: engine:control ─────────────────────────────────────────

    async def serve(self, control: ControlChannel) -> None:
        """engine:control을 끝없이 소비한다. 연결이 끊기면 잠시 뒤 다시 구독한다 (_consume_events와 같은 규칙)."""
        try:
            while True:
                try:
                    async for event in control.events():
                        try:
                            await self.handle_event(event)
                        except Exception:
                            logger.exception("CONTROL_EVENT_FAILED %s", event.get("type"))
                except Exception:
                    logger.exception("CONTROL_LOOP_FAILED")
                await asyncio.sleep(EVENT_RETRY_SEC)
        finally:
            await self.close_all()

    async def handle_event(self, event: dict) -> None:
        """engine:control 이벤트 라우팅 (계약 3.2절 — 이 스트림에는 station.created만 온다)."""
        if event.get("type") == "station.created":
            await self._on_station_created(event)
        elif event.get("type"):
            logger.info("CONTROL_EVENT_IGNORED %s", event.get("type"))

    async def _on_station_created(self, event: dict) -> None:
        station_id = event.get("station_id")
        if not station_id:  # 응답을 보낼 스트림조차 정할 수 없다 — 기록만 남긴다
            logger.error("STATION_CREATED_WITHOUT_ID %s", event.get("event_id"))
            return
        if station_id in self._stations:
            # at-least-once 재전달 — 이미 떠 있는 방을 다시 띄우지 않는다
            logger.info("STATION_CREATED_DUPLICATE %s", station_id)
            return
        raw = event.get("payload") or {}
        try:
            created = StationCreated.model_validate(raw)
            if not await self.voice_known(created.persona.voice):
                raise StationRejected(
                    "unknown_voice",
                    f"persona.voice: {created.persona.voice} — {self.settings.tts} 보이스 목록에 없음")
            await self.start_station(config_from_created(station_id, created, raw))
        except ValidationError as exc:
            await self._reject(station_id, "invalid_payload", error_detail(exc))
        except StationRejected as exc:
            await self._reject(station_id, exc.reason, exc.detail)
        else:
            logger.info("STATION_STARTING %s persona=%s", station_id, created.persona.persona_id)

    async def voice_known(self, voice: str) -> bool:
        """보이스 목록은 한 번 받아 두고, 모르는 ID가 오면 한 번만 다시 받는다 (새로 추가된 보이스)."""
        if self._voice_catalog is None:
            return True
        if self._voice_ids is not None and voice in self._voice_ids:
            return True
        try:
            self._voice_ids = set(await asyncio.to_thread(self._voice_catalog))
        except Exception as exc:
            raise StationRejected("tts_unavailable", f"보이스 목록 조회 실패: {exc}"[:300]) from exc
        return voice in self._voice_ids

    async def _reject(self, station_id: str, reason: str, detail: str) -> None:
        logger.warning("STATION_REJECTED %s %s: %s", station_id, reason, detail)
        transport = self._transport_factory(station_id)
        try:
            await transport.notify_station("station.rejected", {"reason": reason, "detail": detail})
        finally:
            await _close(transport)

    # ── 로컬 실행 ────────────────────────────────────────────────────

    async def run_local(self, config: StationConfig, max_segments: int | None = None,
                        demo_requests: list[str] | None = None) -> None:
        """로컬 실행: 설정 파일의 방 하나를 띄우고 종료까지 대기한다."""
        engine = await self.start_station(config, max_segments=max_segments)
        task = self._tasks[config.station_id]
        if demo_requests:
            asyncio.create_task(self._inject_demo(engine, demo_requests))
        await task

    # ── 스테이션 이벤트 (:in) ─────────────────────────────────────────

    async def _release(self, station_id: str, engine: StationEngine) -> None:
        event_task = self._event_tasks.pop(station_id, None)
        if event_task is not None:
            event_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await event_task
        await _close(engine.transport)

    async def _consume_events(self, engine: StationEngine) -> None:
        """스테이션 이벤트 수신 루프 (설계 문서 5.2).

        이벤트 하나의 처리 실패가 루프를 끊지 않고, 연결이 끊기면 잠시 뒤 다시 구독한다.
        재구독 시 transport가 ACK 못 한 이벤트부터 다시 준다 (at-least-once).
        """
        while True:
            try:
                async for event in engine.transport.events():
                    try:
                        await self._route_station_event(engine, event)
                    except Exception:
                        logger.exception("EVENT_FAILED %s", event.get("type"))
            except Exception:
                logger.exception("EVENT_LOOP_FAILED %s", engine.config.station_id)
            await asyncio.sleep(EVENT_RETRY_SEC)

    async def _route_station_event(self, engine: StationEngine, event: dict) -> None:
        event_type = event.get("type")
        payload = event.get("payload") or {}
        if event_type == "request.arrived":
            age = time.time() - event["at"] if event.get("at") else 0.0
            if age > self.settings.request_max_age_sec and payload.get("request_id"):
                logger.warning("REQUEST_STALE %s age=%.0fs", payload["request_id"], age)
                await engine.reject_stale_request(payload["request_id"])
                return
            kind = payload.get("kind", "story")
            await engine.submit_request(
                # 신청곡의 한마디는 없어도 된다 (계약 3.4절)
                kind, payload.get("body", "") if kind in ("song", "song_request") else payload["body"],
                payload.get("requester_ref", "anonymous"),
                request_id=payload.get("request_id"), nickname=payload.get("nickname"),
            )
        elif event_type == "request.cancelled":
            await engine.on_request_cancelled(payload)
        elif event_type == "board.story":
            engine.on_board_story(payload)
        elif event_type == "board.story.withdrawn":
            engine.on_board_story_withdrawn(payload)
        elif event_type == "backpressure":
            engine.report_backpressure(payload, at=event.get("at"))
        elif event_type == "track.queued":
            engine.on_track_queued(payload)
        elif event_type == "track.started":
            engine.on_track_started(payload)
        elif event_type == "track.skip":  # 청취자 투표로 곡을 넘긴다 (#405)
            engine.on_track_skip(payload)
        elif event_type == "track.suggest_failed":
            engine.on_track_suggest_failed(payload)
        elif event_type == "state.transition":
            # 재생 시작은 segment.started로만 확정한다. PLAYED에서 길이를 빼 추정하던 것은 지웠다 (#157)
            if payload.get("state") == "PUBLISHED":
                engine.on_segment_published(payload.get("segment_id"), payload.get("at"))
        elif event_type == "segment.started":  # 계약 10.6절
            engine.on_segment_started(payload.get("segment_id"), payload.get("started_at"))
        elif event_type == "segment.discarded":  # 코너 변경 — 백엔드가 버린 멘트를 먼저 알린다 (#259)
            await engine.on_segments_discarded(payload)
        elif event_type == "corner.skip":
            engine.on_corner_skip(payload)
        elif event_type == "station.persona_changed":  # 페르소나 전환 — 버린 멘트를 먼저 알린다 (#261)
            await engine.on_persona_changed(payload, voice_known=self.voice_known)
        elif event_type == "station.format_changed":  # 형식 전환 (#260)
            engine.on_format_changed(payload)
        elif event_type == "vote.result":  # 투표 창이 닫혔다 (#279)
            engine.on_vote_result(payload)
        elif event_type == "station.closed":
            engine.stop()  # 방송 태스크가 끝나면 _run_station이 방을 정리한다
        elif event_type:
            logger.info("EVENT_IGNORED %s", event_type)

    async def _inject_demo(self, engine: StationEngine, bodies: list[str]) -> None:
        # 관통 확인용 가짜 요청 — 백엔드 request.arrived 연동(M3) 전까지의 대체물
        await asyncio.sleep(2)
        for body in bodies:
            await engine.submit_request("story", body, requester_ref="demo_user")
            await asyncio.sleep(1)


async def _close(transport) -> None:
    close = getattr(transport, "close", None)
    if close is not None:
        await close()
