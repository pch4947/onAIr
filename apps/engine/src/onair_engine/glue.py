"""접착 요소 사전 렌더 (GlueBank) — 기존 ack 캐시 대체 (ENGINE_ARCHITECTURE 4.5절, CORNER_DESIGN 7.10절).

코너 콜·코너 마무리처럼 매번 같은 문구는 방송 시작 시 한 번 합성해 두고 재사용한다.
지연이 0이라 코너에 들어가자마자 내보내 버퍼 공백을 메운다.
문구는 형식 설정(config/formats)의 call/close 템플릿에 DJ 이름과 코너 이름을 채운 것이다.
DJ 말투가 반말이면 반말 템플릿(casual)을 쓰고, 보낼 때 문구를 대본(text)으로 실어 자막이 뜨게 한다 (#457).
persona 말투로 LLM이 한 번 다듬는 것은 이후 과제다 — 지금은 방송 시작 지연을 늘리지 않는다.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from .domain import SegmentKind, StationProfile, to_audio_ref
from .eval.checks import expected_level
from .format.spec import FormatSpec
from .pipeline.safety import SafetyChecker
from .pipeline.tts import TtsClient

# 백엔드는 glue를 멘트와 같이 BGM 더킹하고, music_ref가 있으면 곡 소개로 다룬다 (#103)
WIRE_KIND = SegmentKind.GLUE
# Gemini TTS는 짧은 문구도 약 7초 걸린다 — 순서대로 합성하면 방송 시작이 그만큼 늦어진다
PRERENDER_CONCURRENCY = 3


class GlueBank:
    def __init__(self, *, tts: TtsClient, audio_root: Path, station_id: str,
                 profile: StationProfile, fmt: FormatSpec, safety: SafetyChecker,
                 subdir: str = "glue"):
        """subdir — 방송 중에 페르소나를 바꾸면 새 폴더에 합성한다. 이전 문구 파일은 아직 재생 전일 수 있다."""
        self._tts = tts
        self._root = Path(audio_root)
        self._dir = self._root / station_id / subdir
        self._profile = profile
        self._fmt = fmt
        self._safety = safety
        self._entries: dict[tuple[str, str], tuple[str, int]] = {}  # (코너, call|close|resume|hold) -> (audio_ref, ms)
        self._texts: dict[tuple[str, str], str] = {}

    @property
    def casual(self) -> bool:
        """DJ 말투가 반말이면 반말 문구를 쓴다 (#457). 말투에 '반말'이 없으면 존댓말이다."""
        return expected_level(self._profile.tone) == "casual"

    def texts(self) -> dict[tuple[str, str], str]:
        """이 형식에서 쓸 문구 전부. 문구가 없는 코너는 접착 요소 없이 바로 단계로 들어간다."""
        out = {}
        casual = self.casual
        for name, corner in self._fmt.corners.items():
            for which in ("call", "close", "resume", "hold"):
                template = corner.glue_text(which, casual)
                if template:
                    out[(name, which)] = template.format(title=corner.title,
                                                         dj=self._profile.dj_name)
        return out

    def check(self) -> None:
        """문구가 안전 규칙을 지키는지 본다. 합성하지 않으므로 바로 끝난다."""
        for (corner, which), text in sorted(self.texts().items()):
            # DJ 이름은 호스트 입력이다 — 고정 문구라도 L2를 거친다
            if violation := self._safety.check_l2(text):
                raise ValueError(f"접착 문구가 안전 규칙에 걸림 ({corner}.{which}): {violation}")

    def __len__(self) -> int:
        return len(self._entries)

    async def prerender(self) -> None:
        self.check()
        items = sorted(self.texts().items())

        slots = asyncio.Semaphore(PRERENDER_CONCURRENCY)

        async def render(i: int, corner: str, which: str, text: str) -> None:
            path = self._dir / f"{corner}_{which}_{i}{self._tts.file_ext}"
            async with slots:
                duration_ms = await self._tts.synthesize(text, path)
            self._entries[(corner, which)] = (to_audio_ref(self._root, path), duration_ms)
            self._texts[(corner, which)] = text

        tasks = [asyncio.create_task(render(i, corner, which, text))
                 for i, ((corner, which), text) in enumerate(items)]
        try:
            await asyncio.gather(*tasks)
        except BaseException:  # 하나라도 실패하면 방송을 시작하지 않으므로 남은 합성을 멈춘다
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    def get(self, corner: str, which: str) -> tuple[str, int] | None:
        return self._entries.get((corner, which))

    def text(self, corner: str, which: str) -> str | None:
        """합성한 문구 — 청취 화면 자막으로 싣는다 (#457). 합성하지 않은 문구는 None."""
        return self._texts.get((corner, which))
