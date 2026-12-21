"""작업별 LLM — 작업마다 모델을 고르고(LlmRouter), 호출 하나하나를 기록한다(TracedLlm).

엔진은 대본 말고도 갈래 계획, 사연 판정, 신청곡 판정 등에 LLM을 쓴다. 작업에 이름을 붙여 두면 한 작업만 다른
모델로 바꿔 보고 되돌릴 수 있고, 바꿀지 정할 근거(토큰, 지연, 실제 입력과 출력)가 작업별로 쌓인다.

- 고르기: 설정 pipeline.llm_tasks. 적지 않은 작업은 기본 LLM(pipeline.llm)을 쓴다.
- 기록: 설정 pipeline.llm_trace. off(안 함) | usage(토큰·지연·결과) | full(프롬프트와 원문 출력까지).
  계측 DB의 llm_log에 남는다. 기록에 실패해도 호출 결과는 그대로 돌려준다 — 방송이 먼저다.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TypeVar

from ..domain import Prompt, Script
from ..telemetry import Telemetry
from .llm import REJECT, LlmCall, LlmClient, make_llm, recording

logger = logging.getLogger(__name__)
T = TypeVar("T")

# 방송 안에서 쓰는 작업. script는 DJ가 말하는 글 전부(이야기 덩어리, 뉴스 다시 쓰기 포함)다 — 한 DJ의 말이
# 멘트마다 다른 모델에서 나오면 말투가 갈린다. 어느 멘트였는지는 기록의 step으로 가른다
STATION_TASKS = ("script", "topic_plan", "topic_facts", "dilemmas", "chat_tone", "story_judge",
                 "song_fit", "song_picks")
PERSONA_DRAFTS = "persona_drafts"  # 방 생성 화면의 DJ 초안 — 방송과 무관하게 엔진 REST가 부른다
TASKS = (*STATION_TASKS, PERSONA_DRAFTS)
TRACE_LEVELS = ("off", "usage", "full")

_KINDS = ("dummy", "claude", "gemini", "openai")
_KEYS = {"llm", "model", "base_url", "reasoning_effort", "api_key_env", "timeout_sec"}
_LABEL_RE = re.compile(r'<data label="([^"]*)">')
_ERROR_MAX_CHARS = 300


@dataclass(frozen=True)
class LlmSpec:
    """LLM 하나를 만드는 설정. 같은 설정이면 클라이언트를 나눠 쓴다."""

    kind: str
    model: str | None = None
    base_url: str | None = None
    reasoning_effort: str | None = None
    api_key_env: str | None = None  # 키가 든 환경변수 이름. None이면 어댑터 기본 (OPENAI_API_KEY 등)
    timeout: float = 20.0
    # 작업별로 붙인 다른 서버 — api_key_env가 없으면 키 없이 부른다. 기본 LLM의 OPENAI_API_KEY를 그 서버에 보내지 않는다
    foreign: bool = False

    def make(self) -> LlmClient:
        api_key = None
        if self.api_key_env:
            api_key = os.environ.get(self.api_key_env)
            if not api_key:  # 방송 도중이 아니라 시작할 때 실패시킨다
                raise RuntimeError(f"llm_tasks의 api_key_env가 가리키는 환경변수가 비어 있습니다: {self.api_key_env}")
        elif self.foreign:
            api_key = ""
        return make_llm(self.kind, model=self.model, base_url=self.base_url, api_key=api_key,
                        reasoning_effort=self.reasoning_effort, timeout=self.timeout)


def check_tasks(raw: object) -> dict[str, dict]:
    """설정 pipeline.llm_tasks 검사 — 오타가 난 작업이 조용히 기본 LLM으로 가지 않게 읽을 때 실패시킨다."""
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise TypeError("llm_tasks는 '작업: {설정}' 꼴이어야 합니다")
    for task, options in raw.items():
        where = f"llm_tasks.{task}"
        if task not in TASKS:
            raise ValueError(f"{where}: 모르는 작업입니다 (가능: {', '.join(TASKS)})")
        if not isinstance(options, Mapping) or not options:
            raise ValueError(f"{where}: 설정이 비었습니다 (가능: {', '.join(sorted(_KEYS))})")
        if unknown := set(options) - _KEYS:
            raise ValueError(f"{where}: 모르는 설정입니다: {', '.join(sorted(map(str, unknown)))}")
        kind = options.get("llm")
        if kind is not None and kind not in _KINDS:
            raise ValueError(f"{where}.llm: {kind} (가능: {', '.join(_KINDS)})")
        if options.get("base_url") and kind not in (None, "openai"):
            raise ValueError(f"{where}: base_url은 openai 호환 서버에만 씁니다")
        if (options.get("base_url") or kind == "openai") and not options.get("model"):
            raise ValueError(f"{where}: model이 필요합니다")
    return {task: dict(options) for task, options in raw.items()}


def _override(default: LlmSpec, options: Mapping) -> LlmSpec:
    """작업 설정을 기본 LLM에 덮는다. 제공자나 서버를 바꾸면 기본 LLM의 설정(추론량 등)은 물려받지 않는다."""
    base = default
    if options.get("base_url"):
        base = LlmSpec("openai", base_url=options["base_url"], foreign=True)
    elif options.get("llm"):
        base = LlmSpec(options["llm"])
    changes = {field: options[key] for key, field in (
        ("model", "model"), ("reasoning_effort", "reasoning_effort"), ("api_key_env", "api_key_env"),
    ) if options.get(key) is not None}
    if options.get("timeout_sec") is not None:
        changes["timeout"] = float(options["timeout_sec"])
    return replace(base, **changes)


# 지금 쓰는 멘트 — 파이프라인이 정하고, 기록이 읽는다. 재시도·예비 호출은 새 태스크로 돌아도 이 값을 물려받는다
_job: ContextVar[tuple[str | None, str | None]] = ContextVar("llm_job", default=(None, None))


@contextlib.contextmanager
def llm_job(job_id: str, step: str) -> Iterator[None]:
    """이 안에서 나간 호출을 멘트(generation_log의 job_id)와 단계에 잇는다."""
    token = _job.set((job_id, step))
    try:
        yield
    finally:
        _job.reset(token)


class TracedLlm:
    """LlmClient를 감싸 호출마다 llm_log에 한 줄을 남긴다. 결과와 예외는 바꾸지 않는다."""

    def __init__(self, inner: LlmClient, task: str, spec: LlmSpec, telemetry: Telemetry, *, full: bool):
        self.inner = inner
        self.task = task
        self._spec = spec
        self._telemetry = telemetry
        self._full = full  # 프롬프트와 출력까지 남긴다

    async def generate(self, prompt: Prompt) -> Script:
        return await self._traced(prompt, "generate", lambda: self.inner.generate(prompt))

    async def complete(self, prompt: Prompt, *, max_tokens: int) -> str:
        return await self._traced(prompt, "complete",
                                  lambda: self.inner.complete(prompt, max_tokens=max_tokens))

    async def _traced(self, prompt: Prompt, method: str, call: Callable[[], Awaitable[T]]) -> T:
        at, started = time.time(), time.perf_counter()
        result, error = "error", None
        with recording() as seen:
            try:
                out = await call()
                text = out.text if isinstance(out, Script) else out
                if seen.output is None:  # 어댑터가 원문을 남기지 않았다 (dummy)
                    seen.output = text
                result = ("refused" if seen.refused or text == REJECT
                          else "truncated" if seen.truncated else "ok")
                return out
            except asyncio.CancelledError:  # 시간 초과, 먼저 끝난 예비 호출 — 나간 요청의 비용은 든다
                result = "cancelled"
                raise
            except Exception as exc:
                error = repr(exc)[:_ERROR_MAX_CHARS]
                raise
            finally:
                self._record(prompt, method, at, time.perf_counter() - started, result, error, seen)

    def _record(self, prompt: Prompt, method: str, at: float, latency: float, result: str,
                error: str | None, seen: LlmCall) -> None:
        job_id, step = _job.get()
        labels = dict.fromkeys(_LABEL_RE.findall(prompt.system) + _LABEL_RE.findall(prompt.user))
        try:
            self._telemetry.log_llm(
                at=at, task=self.task, method=method, job_id=job_id, step=step,
                llm=self._spec.kind, model=getattr(self.inner, "model", None) or self._spec.model,
                base_url=self._spec.base_url, result=result, error=error, latency_sec=round(latency, 3),
                tokens_in=seen.tokens_in, tokens_out=seen.tokens_out,
                tokens_reasoning=seen.tokens_reasoning, tokens_cached=seen.tokens_cached,
                labels=", ".join(labels),
                system=prompt.system if self._full else None, user=prompt.user if self._full else None,
                output=seen.output if self._full else None)
        except sqlite3.Error as exc:  # 방송이 끝나 DB가 닫힌 뒤에 취소된 호출, 디스크 오류
            logger.warning("LLM_TRACE_FAILED %s: %r", self.task, exc)


class LlmRouter:
    """작업 이름 → LLM 클라이언트. 기록을 끄고 작업별 설정이 없으면 모든 작업이 같은 클라이언트를 그대로 쓴다."""

    def __init__(self, default: LlmSpec, tasks: Mapping[str, Mapping] | None = None, *,
                 telemetry: Telemetry | None = None, trace: str = "off"):
        if trace not in TRACE_LEVELS:
            raise ValueError(f"llm_trace: {trace} (가능: {', '.join(TRACE_LEVELS)})")
        self._default = default
        self._tasks = {task: _override(default, options) for task, options in check_tasks(tasks).items()}
        self._telemetry = telemetry
        self._trace = trace
        self._clients: dict[LlmSpec, LlmClient] = {}

    @classmethod
    def from_settings(cls, settings, telemetry: Telemetry | None = None) -> LlmRouter:
        """settings는 EngineSettings (순환 import라 타입을 적지 않는다)."""
        default = LlmSpec(settings.llm, model=settings.llm_model, base_url=settings.llm_base_url,
                          reasoning_effort=settings.llm_reasoning_effort)
        return cls(default, settings.llm_tasks, telemetry=telemetry, trace=settings.llm_trace)

    def client(self, task: str) -> LlmClient:
        """키나 모델이 없으면 RuntimeError."""
        if task not in TASKS:
            raise ValueError(f"모르는 LLM 작업: {task}")
        spec = self._tasks.get(task, self._default)
        if spec not in self._clients:
            self._clients[spec] = spec.make()
        inner = self._clients[spec]
        if self._trace == "off" or self._telemetry is None:
            return inner
        return TracedLlm(inner, task, spec, self._telemetry, full=self._trace == "full")
