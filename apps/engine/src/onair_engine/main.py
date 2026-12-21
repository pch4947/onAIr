"""엔트리포인트 — 설정 로드 후 EngineManager로 로컬 스테이션 기동."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sqlite3
from pathlib import Path

import yaml
from dotenv import load_dotenv

from .domain import StationConfig, StationProfile
from .engine import EngineSettings
from .inputs.talk_bank import shared_bank
from .inputs.topic_usage import DAYS as TOPIC_REUSE_DAYS
from .manager import EngineManager
from .pipeline.embed import make_embedder
from .pipeline.llm_tasks import PERSONA_DRAFTS, TRACE_LEVELS, LlmRouter, check_tasks
from .pipeline.safety import SafetyChecker
from .pipeline.tts import list_gemini_voices
from .telemetry import Telemetry
from .transport import RedisControlChannel

logger = logging.getLogger(__name__)

# apps/engine/.env — 백엔드(apps/backend/.env)와 같은 방식. 키는 설정 파일이 아니라 여기에 둔다
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def load_env(path: Path = ENV_FILE) -> bool:
    """.env를 환경변수로 읽는다. 이미 설정된 OS 환경변수가 우선한다 (백엔드와 동일)."""
    return load_dotenv(path, override=False)


# persona 파일에서 프로필 필드가 아닌 메타데이터 — 읽고 버린다. style은 시나리오 실행기의 페르소나 전환이 쓴다
_PERSONA_META = {"persona_id", "description", "style"}


def load_profile(spec: dict | str | Path) -> StationProfile:
    """station.profile — 필드를 직접 쓰거나 persona 파일(config/personas/*.yaml) 경로를 준다."""
    if not isinstance(spec, dict):
        spec = yaml.safe_load(Path(spec).read_text(encoding="utf-8"))
    profile = StationProfile(**{k: v for k, v in spec.items() if k not in _PERSONA_META})
    if isinstance(spec.get("style"), dict) and spec["style"].get("energy"):
        profile.energy = str(spec["style"]["energy"])  # persona 파일의 폼 선택지 — TTS 말투 지시에 쓴다 (#369)
        profile.humor = str(spec["style"].get("humor") or profile.humor)
    return profile


def _trace_level(value: object) -> str:
    """pipeline.llm_trace — YAML은 따옴표 없는 off를 false로 읽는다."""
    level = "off" if value in (None, False) else str(value)
    if level not in TRACE_LEVELS:
        raise ValueError(f"pipeline.llm_trace: {value} (가능: {', '.join(TRACE_LEVELS)})")
    return level


def load_config(path: Path) -> tuple[StationConfig, EngineSettings]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    st = raw["station"]
    config = StationConfig(
        station_id=st["id"],
        profile=load_profile(st["profile"]),
        broadcast_minutes=int(st.get("broadcast_minutes", 60)),
        format=st.get("format", "talk"),
        corners=st.get("corners"),
        news_sections=st.get("news_sections"),
        intensity=st.get("intensity", "mid"),
        topic=st.get("topic"),
        first_song=st.get("first_song"),
        recent_segments=int(raw.get("context", {}).get("recent_segments", 8)),
    )
    pipe = raw.get("pipeline", {})
    tr = raw.get("transport", {})
    tel = raw.get("telemetry", {})
    settings = EngineSettings(
        transport_kind=tr.get("kind", "stdout"),
        transport_base_url=tr.get("base_url", "http://localhost:3000"),
        # 토큰·비밀번호는 커밋되는 설정 파일이 아니라 환경변수로 받는다
        transport_token=os.environ.get("ONAIR_ENGINE_TOKEN") or tr.get("token"),
        transport_redis_url=(os.environ.get("ONAIR_REDIS_URL")
                             or tr.get("redis_url", "redis://localhost:6379/0")),
        audio_dir=Path(tr.get("audio_dir", "var/audio")),
        # 배포 중에 파일을 고치지 않고 올리고 내릴 수 있게 환경변수가 먼저다
        contract_version=int(os.environ.get("ONAIR_CONTRACT_VERSION") or tr.get("contract_version", 1)),
        sqlite_path=Path(tel.get("sqlite_path", "var/engine_metrics.sqlite")),
        safety_rules_path=Path(pipe.get("safety_rules", "config/safety_rules.yaml")),
        formats_dir=Path(pipe.get("formats_dir", "config/formats")),
        chat_rules_path=Path(pipe.get("chat_rules", "config/chat_rules.yaml")),
        news_feeds_path=Path(pipe.get("news_feeds", "config/news_feeds.yaml")),
        llm=pipe.get("llm", "dummy"),
        llm_model=pipe.get("llm_model"),
        llm_base_url=pipe.get("llm_base_url"),
        llm_reasoning_effort=pipe.get("llm_reasoning_effort"),
        llm_tasks=check_tasks(pipe.get("llm_tasks")),
        llm_trace=_trace_level(pipe.get("llm_trace")),
        emit_corner_changed=bool(pipe.get("emit_corner_changed", False)),
        emit_corner_format=bool(pipe.get("emit_corner_format", False)),
        emit_votes=bool(pipe.get("emit_votes", False)),
        emit_song_picks=bool(pipe.get("emit_song_picks", False)),
        vote_window_sec=float(pipe.get("vote_window_sec", 60.0)),
        talk_bank_dir=Path(pipe["talk_bank"]) if pipe.get("talk_bank") else None,
        talk_bank_cache=Path(pipe.get("talk_bank_cache", "var/talk_bank.sqlite")),
        embedder=pipe.get("embedder", "dummy"),
        topic_usage_path=Path(pipe["topic_usage"]) if pipe.get("topic_usage") else None,
        topic_reuse_days=float(pipe.get("topic_reuse_days", TOPIC_REUSE_DAYS)),
        topic_facts=tuple(pipe.get("topic_facts") or ()),
        topic_facts_contact=str(pipe.get("topic_facts_contact") or ""),
        tts=pipe.get("tts", "dummy"),
        tts_voice=pipe.get("tts_voice"),
        tts_cache_dir=Path(pipe["tts_cache_dir"]) if pipe.get("tts_cache_dir") else None,
        pause_ms=int(pipe.get("pause_ms", 0)),
        hedge=bool(pipe.get("hedge", True)),
        tts_split_chars=int(pipe.get("tts_split_chars", 0)),
        tts_style=bool(pipe.get("tts_style", False)),
        tts_pauses=bool(pipe.get("tts_pauses", False)),
        tts_vocal_tags=bool(pipe.get("tts_vocal_tags", False)),
        talk_gist=int(pipe.get("talk_gist", 0)),
        tts_moods=dict(pipe.get("tts_moods") or {}),
        max_concurrent_generations=int(pipe.get("max_concurrent_generations", 2)),
        dummy_tracks=bool(pipe.get("dummy_tracks", True)),
        target_buffer_sec=float(pipe.get("target_buffer_sec", 30)),
        request_max_age_sec=float(pipe.get("request_max_age_sec", 600)),
        api_host=str(raw.get("api", {}).get("host", "127.0.0.1")),
        api_port=int(raw.get("api", {}).get("port", 8100)),
        draft_timeout_sec=float(raw.get("api", {}).get("draft_timeout_sec", 30)),
    )
    return config, settings


def add_llm_args(parser: argparse.ArgumentParser) -> None:
    """LLM 선택 옵션 — onair-engine과 onair-eval이 같이 쓴다."""
    parser.add_argument("--llm", choices=["dummy", "claude", "gemini", "openai"], default=None,
                        help="설정 파일의 pipeline.llm을 덮어쓴다")
    parser.add_argument("--llm-model", default=None, metavar="MODEL",
                        help="설정 파일의 pipeline.llm_model을 덮어쓴다")
    parser.add_argument("--llm-base-url", default=None, metavar="URL",
                        help="openai 호환 서버 주소 (Qwen DashScope, Ollama 등)")
    parser.add_argument("--llm-reasoning-effort", default=None, metavar="EFFORT",
                        help="설정 파일의 pipeline.llm_reasoning_effort를 덮어쓴다 (추론 모델용, 예: low)")


def apply_llm_args(settings: EngineSettings, args: argparse.Namespace) -> None:
    if args.llm:
        settings.llm = args.llm
        if args.llm == "dummy":  # 무료로 흐름만 보려는 실행이다 — 작업별 설정이 실제 LLM을 부르지 않게 한다
            settings.llm_tasks = {}
    if args.llm_model:
        settings.llm_model = args.llm_model
    if args.llm_base_url:
        settings.llm_base_url = args.llm_base_url
    if args.llm_reasoning_effort:
        settings.llm_reasoning_effort = args.llm_reasoning_effort


async def _warm_talk_bank(settings: EngineSettings) -> None:
    """이야깃거리 벡터 캐시를 미리 채운다 (#332) — 배포 뒤 첫 방송이 검색을 기다리다 놓치지 않게."""
    try:
        made = await shared_bank(settings.talk_bank_dir, make_embedder(settings.embedder),
                                 settings.talk_bank_cache).index()
        logger.info("TALK_BANK_READY 새로 만든 벡터 %d건", made)
    except (RuntimeError, ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:  # 키 누락·임베딩 실패·파일 오류
        logger.warning("TALK_BANK_WARM_FAILED %s", exc)


async def _serve(manager: EngineManager, settings: EngineSettings, *, with_stations: bool) -> None:
    """엔진 REST(+ engine:control 소비). 둘 중 하나가 끝나면 함께 끝낸다."""
    from .api import create_app, serve_api  # fastapi는 선택 의존성 — 쓸 때만 불러온다
    from .personas import PersonaDrafter

    # 초안은 방송과 무관해 스테이션 id가 없다. 계측 DB는 기록을 켰을 때만 연다
    telemetry = Telemetry(settings.sqlite_path, "") if settings.llm_trace != "off" else None
    drafter = PersonaDrafter(lambda: LlmRouter.from_settings(settings, telemetry).client(PERSONA_DRAFTS),
                             SafetyChecker(settings.safety_rules_path))
    if settings.transport_token is None:
        logger.warning("ONAIR_ENGINE_TOKEN이 없어 엔진 REST를 인증 없이 엽니다 (루프백 전용)")
    app = create_app(manager, drafter, settings, settings.transport_token)
    tasks = [asyncio.create_task(serve_api(app, settings))]
    if with_stations and settings.talk_bank_dir is not None:
        warm = asyncio.create_task(_warm_talk_bank(settings))  # 끝나기를 기다리지 않는다 — 실패해도 방송은 한다
        warm.add_done_callback(lambda task: task.cancelled() or task.exception())
    if with_stations:
        tasks.append(asyncio.create_task(
            manager.serve(RedisControlChannel(settings.transport_redis_url))))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()  # 예외가 있으면 여기서 올린다
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if telemetry is not None:
            telemetry.close()


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="onair-engine", description="onAIr 대본 엔진")
    parser.add_argument("--config", type=Path, default=Path("config/station.example.yaml"))
    parser.add_argument("--max-segments", type=int, default=None,
                        help="N개 제출 후 종료 (관통 테스트용)")
    parser.add_argument("--demo-request", action="append", default=[], metavar="TEXT",
                        help="기동 2초 후 주입할 가짜 청취자 요청 (반복 지정 가능)")
    parser.add_argument("--persona", type=Path, default=None, metavar="FILE",
                        help="설정 파일의 station.profile을 persona 파일로 덮어쓴다")
    parser.add_argument("--format", choices=["music", "talk", "news"], default=None,
                        help="설정 파일의 station.format을 덮어쓴다 (config/formats/*.yaml)")
    add_llm_args(parser)
    parser.add_argument("--tts", choices=["dummy", "google", "edge", "gemini", "cartesia"], default=None,
                        help="설정 파일의 pipeline.tts를 덮어쓴다")
    parser.add_argument("--embedder", choices=["dummy", "gemini"], default=None,
                        help="설정 파일의 pipeline.embedder를 덮어쓴다 (이야깃거리 검색, #332)")
    parser.add_argument("--list-voices", action="store_true",
                        help="Gemini 보이스 목록(ID·이름·성별·한국어 여부)을 출력하고 종료 — "
                             "pipeline.tts_voice에 쓸 ID")
    parser.add_argument("--transport", choices=["stdout", "http", "redis"], default=None,
                        help="설정 파일의 transport.kind 덮어쓰기 (관통 테스트용)")
    parser.add_argument("--backend-url", default=None, metavar="URL",
                        help="설정 파일의 transport.base_url 덮어쓰기")
    parser.add_argument("--serve", action="store_true",
                        help="운영 모드 — engine:control의 station.created마다 방을 띄우고 엔진 REST도 연다 "
                             "(transport.kind=redis 필요, 설정 파일의 station은 쓰지 않음)")
    parser.add_argument("--api", action="store_true",
                        help="엔진 REST만 연다 (방 생성 화면 개발용 — Redis 불필요)")
    args = parser.parse_args(argv)
    # load_config가 ONAIR_REDIS_URL 등을 읽으므로 그보다 먼저 불러온다
    load_env()
    if args.list_voices:
        for v in list_gemini_voices():
            native = "ko" if v["native"] else "other"
            print(f"{v['id']}\t{v['name']}\t{v['gender'] or '-'}\t{native}")
        return

    # 생성된 대본을 SCRIPT 라인으로 보여준다 (SUBMIT 페이로드에는 대본 텍스트가 없다)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    config, settings = load_config(args.config)
    if args.persona:
        config.profile = load_profile(args.persona)
    if args.format and args.format != config.format:
        # 호스트 선택(코너·분야)은 형식마다 다르다 — 형식을 바꾸면 그 형식의 기본값을 쓴다
        config.format, config.corners, config.news_sections = args.format, None, None
    apply_llm_args(settings, args)
    if args.tts:
        settings.tts = args.tts
    if args.embedder:
        settings.embedder = args.embedder
    if args.transport:
        settings.transport_kind = args.transport
    if args.backend_url:
        settings.transport_base_url = args.backend_url
    manager = EngineManager(settings)
    if args.serve or args.api:
        if args.serve and settings.transport_kind != "redis":
            parser.error("--serve는 transport.kind=redis가 필요합니다 (--transport redis)")
        # 운영에서는 백엔드가 알려 준 곡(track.queued)만 소개한다
        settings.dummy_tracks = False
        main = _serve(manager, settings, with_stations=args.serve)
    else:
        main = manager.run_local(
            config, max_segments=args.max_segments, demo_requests=args.demo_request,
        )
    try:
        asyncio.run(main)
    except KeyboardInterrupt:
        pass
