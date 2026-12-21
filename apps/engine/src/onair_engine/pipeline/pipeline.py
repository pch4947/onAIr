"""생성 파이프라인 — 프롬프트 → LLM(L1) → 인용 검사 → L2 → TTS → 패키징 (설계 문서 4.4).

모든 단계 경계에서 타임스탬프를 기록한다. 안전 검사는 전부 제출 이전에 끝난다.
실패 처리(MVP 규칙, 설계 문서 4.4): LLM/TTS 호출은 1회 재시도하고, 재실패하면
더미 LLM의 고정 filler 대본으로 대체한다 — 방송은 제공자 장애로 멈추지 않는다.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar

from ..corners.steps import build_prompt, split_block
from ..domain import (
    BlockScript,
    GenerationJob,
    Material,
    Prompt,
    Script,
    SegmentKind,
    SegmentSubmission,
    StationProfile,
    new_id,
    to_audio_ref,
)
from ..prompt_data import RECENT, WORN, data_block
from ..telemetry import Telemetry
from .llm import REJECT, VOCAL_TAGS, DummyLlmClient, LlmClient, LlmError, strip_vocal
from .llm_tasks import llm_job
from .repeats import WornPhrases, has_phrase
from .safety import SafetyChecker, Subjective, split_sentences
from .tts import TtsClient, TtsQuotaError, trim_trailing_silence

_ATTEMPTS = 2  # 최초 1회 + 재시도 1회
# 앞 멘트의 대본이 나올 때까지 기다리는 상한 — 넘으면 앞 멘트를 모르는 채로 쓴다. 앞 호출이 느릴 때
# 뒤 멘트까지 늦어져 무음이 되는 것보다 낫다 (LLM 호출은 보통 1.5초, 드물게 20초)
_CONTEXT_WAIT_SEC = 3.0
# 예비 호출을 겹쳐 보내는 기준 [임시값] (#340). 서버 기록(2026-11-20)의 평소 분포보다 뚜렷이 늦은 때다 —
# 이야기 멘트의 LLM은 중앙값 3.8초·95% 7.3초, TTS는 중앙값 7.1초·95% 8.9초, 문자 소개의 TTS는 12.0초·14.2초
HEDGE_LLM_SEC = 8.0
HEDGE_LLM_BLOCK_SEC = 12.0  # 덩어리 대본은 문단 여러 개를 한 번에 쓴다
_HEDGE_TTS_BASE_SEC, _HEDGE_TTS_PER_CHAR_SEC = 6.5, 0.07
_HEDGE_TTS_MIN_SEC, _HEDGE_TTS_MAX_SEC = 10.0, 22.0


# "답으로 온 글은 없어서", "아직 답은 없네요" — 답을 받는 멘트가 답이 없다고 말하는 대목 (#348).
# '답답할 때는 없으니까'는 아니다: 답 바로 뒤에 답이 오지 않고, 답 앞에 다른 글자가 붙지 않는다('대답'은 본다)
_NO_ANSWER = re.compile(r"(?<![가-힣])대?답(?!답)[^.?!,]{0,14}?(?:없|안 왔|오지 않|못 받)")
# 문장 머리의 "…없어서, " 꼴이면 그 마디만 덜어 낸다 — 뒤에 DJ 자신의 답이 이어진다
_NO_ANSWER_CLAUSE = re.compile(
    r"^[^.?!,]{0,8}?(?<![가-힣])대?답(?!답)[^.?!,]{0,14}?(?:없|안 왔|오지 않|못 받)[^.?!,]{0,6}?"
    r"(?:어서|아서|으니까|으니|지만|는데|고|서)\s*,?\s*")
_MIN_REST_CHARS = 8  # 마디를 덜고 남은 말이 이보다 짧으면 문장째 뺀다


def drop_no_answer(text: str) -> str:
    """답을 받는 멘트에서 답이 없다는 말을 걷어낸다. 걷어낼 것이 없거나 다 사라지면 그대로 돌려준다.

    청취자가 곡이 나가는 동안 글을 여덟 건 보냈는데 "답으로 온 글은 없어서, 저는 달걀이나…"라고 했다
    (2026-11-20 실제 방송). 프롬프트는 그 말을 하지 말라고 하지만 드물게 나온다 — 같은 상황을 120번 다시 돌렸을 때는
    한 번도 나오지 않아, 프롬프트를 고쳐서는 고쳐졌는지 잴 수 없다. 그래서 규칙으로 잡는다.
    """
    if not _NO_ANSWER.search(text):
        return text
    kept = []
    for sentence in split_sentences(text):
        if not _NO_ANSWER.search(sentence):
            kept.append(sentence)
            continue
        rest = _NO_ANSWER_CLAUSE.sub("", sentence, count=1)
        if rest != sentence and len(rest) >= _MIN_REST_CHARS and not _NO_ANSWER.search(rest):
            kept.append(rest)
    return " ".join(kept) if kept else text


def tts_hedge_sec(text: str) -> float:
    """이 대본의 합성이 이만큼 지나도 끝나지 않으면 늦은 것이다 — 합성 시간은 대본 길이에 비례한다."""
    return min(_HEDGE_TTS_MAX_SEC, max(_HEDGE_TTS_MIN_SEC, _HEDGE_TTS_BASE_SEC + _HEDGE_TTS_PER_CHAR_SEC * len(text)))
BLOCK_MAX_TOKENS = 1500  # 덩어리는 멘트 서너 개 분량이다. 추론 모델은 생각하는 데도 출력 한도를 쓴다
_FAILED = object()  # _write: LLM이 재시도까지 실패했다
# 뉴스 내용을 전하는 단계 — 주관 표현 규칙은 여기에만 건다. 뉴스 형식의 오프닝·엔딩 인사에는 걸지 않는다
_NEWS_STEP = "news_"
_PENDING_AIR_MAX = 256
VOCAL_TAG_NAMES = re.compile("<(" + "|".join(VOCAL_TAGS) + ")>")  # 기록에 남길 태그 이름
# 웃음 사이의 간격 [임시값] — 대본은 농담을 받는 멘트 30개 중 29개에 웃음을 넣었다(2026-11-22, var/vocal_check.py).
# 농담마다 웃으면 틀이 된다. 이 시간 안에 한 번 웃었으면 다음 태그는 소리로 내지 않는다
VOCAL_GAP_SEC = 120.0
# 입버릇 없이 이만큼의 멘트가 지나면 다음 멘트에 입버릇을 쓸 차례라고 알린다 [임시값] (#454).
# "어울릴 때만 가끔 쓴다"고만 하면 LLM은 거의 쓰지 않았다 — 평가 시나리오 멘트 153개 중 5개(3%)
SIGNATURE_GAP = 5
# 인용 검사 — 채팅 글자 bigram 중 이만큼이 대본에 있으면 인용한 것으로 본다 [예시].
# LLM은 "컵라면이요"를 "컵라면이라고"처럼 어미를 바꿔 인용하므로 문자열 그대로는 비교하지 않는다
QUOTE_MATCH = 0.5
# 풀어서 한 인용 — 청취자가 한 말이라고 밝혔으면("~냐고 물어보신 분이 있네요") 일치 비율이 이만큼만 돼도
# 인용으로 본다. 2026-11-12 평가(채팅 162건)에서 누락 58건 중 43건이 이런 대본이었고, 그 일치 비율은
# 0.25~0.46에 몰려 있었다. 0.2 아래는 채팅의 낱말이 거의 남지 않은 대본이다 (ENGINE_TUNING_LOG T-006) [실험 T-006]
PARAPHRASE_MATCH = 0.2
# 청취자가 한 말이라고 밝히는 표현. "~하신 분이 있네요", "~라는 분도 계시네요", "~냐고 물어보신",
# 그리고 청취자를 바로 부르는 "~라고 하신 분, …" (인용 조사 뒤에 '분'이 온다)
# 밝히는 꼴을 돌려 쓰면서(T-021) 글을 가리키는 꼴도 넣었다 — "~라는 글이 왔어요", "~냐는 질문".
# "~냐고 궁금해하신 분"은 "김치냐 우유냐 궁금해하신 분"처럼 인용 조사 없이 나온다(작은 확인 20건 중 7건)
_ATTRIBUTION = re.compile(
    r"(분|사람)(들)?(이|도|께서)?\s?(있|계시|계신|많)|물어보|물어본|물으신|물으셨|궁금해\s?하(신|셨|시는)"
    r"|(다고|라고|냐고|자고|다는|라는|냐는)[^.?!,]{0,12}(분|사람)"
    r"|(다는|라는|냐는)\s?(글|채팅|이야기|말씀|질문|메시지)")
# DJ를 부르는 말 — DJ는 이 부분을 되읽지 않으므로 풀어서 한 인용을 볼 때는 비교에서 뺀다
# ("DJ님은 뭐 드셨어요?" → "뭐 먹었냐고 물어보신 분이 있네요")
_ADDRESS = re.compile(r"(DJ|디제이)\s?님?(은|는|이|가|도|께|께서)?[,\s]*", re.IGNORECASE)


def quote_match(chat: str, script: str, *, without_address: bool = False) -> float:
    """채팅의 글자 두 개 묶음 가운데 대본에도 있는 비율 (0~1). without_address면 DJ를 부르는 말을 빼고 센다."""
    def bigrams(text: str) -> set[str]:
        chars = [c for c in text if c.isalnum()]
        return {a + b for a, b in itertools.pairwise(chars)}

    want = (bigrams(_ADDRESS.sub("", chat)) if without_address else set()) or bigrams(chat)
    if not want:  # '!!'나 한 글자처럼 묶을 글자가 없는 채팅 — 비교할 것이 없으니 인용된 것으로 본다
        return 1.0
    return len(want & bigrams(script)) / len(want)


def attributed(script: str) -> bool:
    """대본이 청취자가 한 말이라고 밝히는가."""
    return _ATTRIBUTION.search(script) is not None


def quoted(chat: str, script: str, name: str | None = None) -> bool:
    """대본에 채팅이 인용됐는가 (CORNER_DESIGN 5.1절 — 넣었으면 반드시 인용한다, 빠졌으면 되돌린다).

    글자가 절반 넘게 겹치거나, 청취자의 말이라고 밝히면서 풀어 말했으면 인용이다. 답만 하고
    누가 물었는지 말하지 않은 대본은 인용이 아니다 — 청취자가 자기 채팅인 줄 알 수 없다.
    """
    if quote_match(chat, script) >= QUOTE_MATCH:
        return True
    named = bool(name) and name in script  # 닉네임을 불러 누구의 말인지 밝혔다 (#399)
    return (named or attributed(script)) and quote_match(chat, script, without_address=True) >= PARAPHRASE_MATCH


def read_aloud(must_read: str, script: str) -> bool:
    """대본이 그 글을 그대로 읽었는가 (CORNER_DESIGN 5.3절). 낭독은 풀어 말하면 안 된다 — 밝히는 말로 봐주지 않는다."""
    return quote_match(must_read, script) >= QUOTE_MATCH


_WORD = re.compile(r"[가-힣]{2,}")
_MENTION_STEMS = 2


def mentioned(chat: str, script: str, question: str = "") -> bool:
    """대본이 그 채팅의 내용을 풀어서 전했는가 — 질문에 없는 낱말의 앞 두 글자가 둘 넘게 겹친다.

    답을 받는 멘트의 후보에만 쓴다. "무조건 야채요ㅋㅋ 종이 껍질 뜯을 때 붙은 만두피 갉아먹는 게…"를
    "무조건 야채라고 하신 분, 만두피까지 챙겨 드시는 재미가"로 받으면 글자 일치가 0.18이라 받지 않은 것으로 보고
    되돌렸고, 다음 멘트가 같은 글을 또 받았다 (실행 20261119-164247: 되돌린 101건 중 적어도 7건).

    질문에 있는 낱말은 세지 않는다 — 답 후보와 대본은 질문의 낱말을 어차피 함께 쓴다. 질문의 낱말까지 세어
    셋을 요구했을 때는 "큰 걸 골라 어머니와 나눠 먹는다고 하신 분, 김치까지…"를 놓쳐 또 받았고, DJ가 자기 답만
    한 멘트를 받은 것으로 보기도 했다 (기록된 후보 324건: 놓친 것 5건, 잘못 받은 것으로 본 것 2건 — T-019).
    """
    def stems(text: str) -> set[str]:
        return {word[:2] for word in _WORD.findall(_ADDRESS.sub("", text))}

    return len((stems(chat) & stems(script)) - stems(question)) >= _MENTION_STEMS


T = TypeVar("T")

logger = logging.getLogger(__name__)


class GenerationPipeline:
    def __init__(self, *, station_id: str, profile: StationProfile,
                 llm: LlmClient, tts: TtsClient, safety: SafetyChecker,
                 telemetry: Telemetry, audio_root: Path, recent_segments: int = 8, hedge: bool = True):
        self.station_id = station_id
        self.profile = profile
        self.llm = llm
        self.tts = tts
        self.safety = safety
        self.telemetry = telemetry
        # audio_root는 백엔드와 공유하는 오디오 루트, audio_dir은 이 스테이션의 하위 디렉토리
        self.audio_root = Path(audio_root)
        self.audio_dir = self.audio_root / station_id
        # 제공자 장애 시 대체 대본 — 네트워크 없이 즉시 나온다
        self._fallback_llm = DummyLlmClient(delay_sec=0)
        self._hedge = hedge  # 느린 호출에 예비 호출을 겹쳐 보낸다 (_retry)
        self._hedging: set[str] = set()  # 예비 호출이 나가 있는 단계 — 단계마다 한 번에 하나만
        # 방송 맥락 = 최근 N개 대본 (확인 10). 실 LLM이 매번 같은 인사로 시작하지 않게 한다
        self._recent: deque[str] = deque(maxlen=recent_segments)
        # 방송 전체에서 여러 멘트에 나온 구절 — 직전 멘트 창 밖에서 되풀이되는 말을 잡는다 (repeats.py)
        self._worn = WornPhrases()
        # 생성했지만 아직 송출 확인이 안 된 대본 (context-memory 3.1절 pending_air)
        self._pending_air: dict[str, str] = {}
        self._vocal: dict[str, str] = {}  # 대본 글자 → 발성 태그가 든 합성용 글 (#369)
        self._last_vocal_at = float("-inf")
        # 대본은 한 번에 하나씩 쓴다 — 뒤 멘트가 앞 멘트의 대본을 보고 쓰게 한다. 합성은 그대로 동시에 돈다.
        # 예전에는 합성이 끝나야 맥락에 들어가서, 동시에 만든 멘트의 절반이 앞 멘트를 모르고 썼다 (#262)
        self._script_lock = asyncio.Lock()
        self._persona_no = 0  # 페르소나를 바꾼 횟수 — 바꾸기 전에 쓰기 시작한 대본을 맥락에 넣지 않는다
        self._since_signature = 0  # 입버릇 없이 지나간 멘트 수 (#454)

    def switch_persona(self, profile: StationProfile, tts: TtsClient) -> None:
        """이 뒤로 쓰는 대본과 합성이 새 페르소나의 것이다 (#261).

        직전 멘트 맥락은 비운다 — 이전 DJ가 한 말이라 "방금 한 말에 이어서"가 맞지 않고, 말투가 옮아간다.
        """
        self.profile = profile
        self.tts = tts
        self._recent.clear()
        self._worn.clear()
        self._since_signature = 0
        self._persona_no += 1

    def cut_block(self, block: BlockScript, kept: int) -> None:
        """덩어리의 kept번째 문단부터는 나가지 않는다 — 직전 멘트 맥락에서도 뺀다 (#460).

        맥락에는 대본을 쓰는 즉시 덩어리 전체가 들어간다. 두면 다음 멘트가 나가지 않은 문단을 "방금 한 말"로 보고 잇는다.
        """
        for text in block.cut(kept):
            if text in self._recent:
                self._recent.remove(text)

    def script_of(self, segment_id: str) -> str | None:
        """아직 송출 확인이 안 된 세그먼트의 대본. 모르는 세그먼트면 None."""
        return self._pending_air.get(segment_id)

    def take_aired(self, segment_id: str) -> str | None:
        """PUBLISHED를 받은 세그먼트의 대본. 재전달이나 모르는 세그먼트면 None."""
        return self._pending_air.pop(segment_id, None)

    @property
    def tts_blocked_until(self) -> float:
        """TTS 한도 초과로 호출하지 않는 시각까지. 그동안 생성해도 합성할 수 없다."""
        return getattr(self.tts, "blocked_until", 0.0)

    async def run(self, job: GenerationJob) -> SegmentSubmission | None:
        """성공 시 제출 페이로드, REJECT 시 None.

        input_refs는 이 멘트가 반영한 청취자 입력이다 — 넣은 입력이 대본에 실제로 들어갔을 때만 싣는다.
        빠진 입력은 스케줄러가 되돌린다. request_ref는 그 첫 건이다(계약 v1). LLM/TTS가 재시도까지 실패하면 filler 대체
        세그먼트를 돌려준다(곡 소개였다면 music_ref는 유지한다 — 곡 재생이 멘트 실패에 막히지 않게).
        """
        if job.block is not None and job.part > 0:
            return await self._run_part(job)
        try:
            with llm_job(job.job_id, job.step):
                written = await self._write_in_turn(job)
        finally:
            if job.block is not None:  # 어떻게 끝났든 나머지 문단 작업이 기다리지 않게 한다
                job.block.fail()
        if written is _FAILED:
            return await self._fallback(job)
        if written is None:
            return None
        script, refs = written
        try:
            return await self._voice(job, script, time.time(), refs)
        except _TtsFailed:
            return await self._fallback(job)

    def _keep_vocal(self, text: str, spoken: str | None) -> None:
        """발성 태그가 든 합성용 글을 대본 글자에 묶어 둔다 — 합성할 때 찾아 쓴다 (_voice)."""
        if not spoken or spoken == text:
            return
        self._vocal[text] = spoken
        while len(self._vocal) > _PENDING_AIR_MAX:
            self._vocal.pop(next(iter(self._vocal)))

    async def _write_in_turn(self, job: GenerationJob):
        """앞 멘트의 대본이 나온 뒤에 쓴다. 앞 호출이 오래 걸리면 기다리지 않고 쓴다."""
        try:
            await asyncio.wait_for(self._script_lock.acquire(), _CONTEXT_WAIT_SEC)
        except TimeoutError:
            return await self._write(job)
        try:
            return await self._write(job)
        finally:
            self._script_lock.release()

    async def _write(self, job: GenerationJob):
        """대본을 쓰고 검사해 맥락에 넣는다. (대본, 반영한 입력들) · None(거부) · _FAILED(LLM 장애)."""
        # [1] 프롬프트 구성 (L1 지시 내장 + 방송 맥락)
        t0 = time.time()
        persona_no = self._persona_no
        prompt = self._with_context(
            build_prompt(job.step, job.material, self.profile, plain=job.plain), plain=job.plain)
        if note := self._signature_note(job):
            prompt = Prompt(system=prompt.system + note, user=prompt.user)

        # [2] LLM 호출
        try:
            if job.block is not None:
                texts = await self._retry(job, "llm", lambda: self._write_block(prompt, job.block.parts),
                                          hedge_after=HEDGE_LLM_BLOCK_SEC)
                script = Script(text=texts[0])
            else:
                script = await self._retry(job, "llm", lambda: self.llm.generate(prompt),
                                           hedge_after=HEDGE_LLM_SEC)
                texts = [script.text]
                self._keep_vocal(script.text, script.spoken)
        except Exception:
            logger.exception("LLM_FAILED %s %s", job.job_id, job.corner_type)
            return _FAILED
        t1 = time.time()
        job.script_chars = len(script.text)
        self._log(job, "llm", t0, t1, "ok")
        if script.text.strip() == REJECT:
            self._log(job, "l1", t1, t1, "reject")
            return None

        # 답을 받는 멘트가 "답으로 온 글은 없어서"라고 말하면 그 말을 걷어낸다 (#348)
        if job.material.extra.get("asked"):
            trimmed = [drop_no_answer(text) for text in texts]
            if trimmed != texts:
                logger.info("NO_ANSWER_TRIMMED %s [%s] %s", job.job_id, job.corner_type, script.text)
                self._log(job, "no_answer", t1, time.time(), "trimmed")
                texts = trimmed
                script = Script(text=texts[0])
                job.script_chars = len(script.text)

        # 뉴스 대본에 DJ의 의견·평가·전망이 섞였으면 한 번 다시 쓰고, 그래도 남으면 그 문장을 뺀다 (CORNER_DESIGN 6.4절)
        if job.step.startswith(_NEWS_STEP):
            script = await self._objective(job, prompt, script)
            if script is None:
                return None
            texts = [script.text]
            job.script_chars = len(script.text)

        # [3] 인용 검사 — 입력마다 본다. 빠진 입력은 싣지 않아 스케줄러가 되돌리게 한다
        refs: list[str] = []
        feature = job.material.feature_ref
        # 낭독은 대본에 글이 들어갔는지 본다(긴 사연은 그대로 읽을 앞부분만 — steps.message_step).
        # 게시판 사연·신청곡은 DJ가 풀어 말하므로 비교하지 않는다
        if feature and (job.material.must_read is None
                        or self._check_quote(job, "read", job.material.must_read, script.text, t1, feature)):
            refs.append(feature)
        # 골라 받으라고 준 후보(답을 받는 멘트)는 받지 않아도 누락이 아니다
        kind = "candidate" if job.material.extra.get("optional_quotes") else "chat"
        for quote in job.material.quotes:
            if self._check_quote(job, kind, quote.body, script.text, t1, quote.request_id):
                refs.append(quote.request_id)
        # 분위기로 전한 반응은 대본에 글이 그대로 들어가지 않는다 — 검사하지 않고 싣는다
        refs.extend(req.request_id for req in job.material.mood)

        # [4] L2 출력단 검사 — 덩어리는 문단마다 보고, 걸린 문단부터 뒤는 버린다
        clean = list(itertools.takewhile(lambda text: self.safety.check_l2(text) is None, texts))
        self._log(job, "l2", t1, time.time(), "ok" if clean else "reject")
        if not clean:
            return None
        # 합성을 기다리지 않고 맥락에 넣는다 — 바로 뒤 멘트가 이 대본을 보고 쓴다.
        # 쓰는 사이 페르소나가 바뀌었으면 이전 DJ의 대본이고 방송에도 나가지 않는다 — 넣지 않는다
        if persona_no == self._persona_no:
            # 쓰는 사이 채팅이 와서 끊은 덩어리는 나갈 문단만 넣는다 (cut_block)
            said = clean if job.block is None else job.block.keep(clean)
            self._recent.extend(said)
            if not job.plain:  # 뉴스는 "~에 따르면"처럼 되풀이해야 하는 말이 있다 — 세지 않는다
                for text in said:
                    self._worn.add(text, prompt.user, own=self.profile.signature_phrases)
                    used = has_phrase(text, self.profile.signature_phrases)
                    self._since_signature = 0 if used else self._since_signature + 1
        if job.block is not None:
            job.block.resolve(clean)
        return script, refs

    async def _objective(self, job: GenerationJob, prompt: Prompt, script: Script) -> Script | None:
        """뉴스 대본에서 주관 표현을 걷어낸다 — 깨끗하면 그대로, 걸리면 다시 쓴 것이나 걸린 문장을 뺀 것. 남는 게 없으면 None.

        프롬프트 지시만으로는 결정적으로 지킬 수 없다. 다시 쓰기는 한 번만 한다 — 뉴스 멘트는 방송을 채우는
        분량이라 오래 붙잡지 않는다. 설계의 "소재 문장 요약 템플릿" 대신 걸린 문장만 뺀다: DJ 말투가 유지되고,
        남은 문장은 이미 소재에 근거한 사실이다.
        """
        phrases = self.profile.signature_phrases
        found = self.safety.check_news(script.text, phrases)
        if not found:
            return script
        started = time.time()
        self._note_subjective(job, found)
        note = ("\n방금 쓴 대본에 DJ의 의견·평가·전망으로 읽히는 표현이 있었다: "
                + ", ".join(sorted({hit.match for hit in found}))
                + ". 이런 표현과 그 문장 없이, 소재에 있는 사실만으로 다시 쓴다.")
        try:
            again = await self.llm.generate(Prompt(system=prompt.system, user=prompt.user + note))
        except Exception:  # 다시 쓰지 못했다 — 처음 대본에서 걸린 문장을 뺀다
            logger.exception("SUBJECTIVE_REWRITE_FAILED %s %s", job.job_id, job.corner_type)
            again = None
        if again is not None and again.text.strip() and again.text.strip() != REJECT:
            still = self.safety.check_news(again.text, phrases)
            if not still:
                self._log(job, "subjective", started, time.time(), "rewritten")
                return again
            self._note_subjective(job, still)
            if len(still) <= len(found):
                script, found = again, still
        bad = {hit.sentence for hit in found}
        kept = [s for s in split_sentences(script.text) if s not in bad]
        self._log(job, "subjective", started, time.time(), "trimmed" if kept else "reject")
        return Script(text=" ".join(kept)) if kept else None

    def _note_subjective(self, job: GenerationJob, found: list[Subjective]) -> None:
        for hit in found:
            logger.info("SUBJECTIVE %s [%s] %s: %s", job.job_id, hit.rule, hit.match, hit.sentence)
        self.telemetry.log_subjective(job.job_id, job.corner_type, job.step, found)

    async def _write_block(self, prompt: Prompt, parts: int) -> list[str]:
        """이야기 덩어리를 한 번에 쓰고 문단으로 나눈다. 문단을 못 얻으면 LlmError — 다시 부른다."""
        raw = await self.llm.complete(prompt, max_tokens=BLOCK_MAX_TOKENS)
        tagged = split_block(raw, parts, keep_vocal=True)
        if not tagged:
            raise LlmError("덩어리 대본에서 문단을 얻지 못했습니다")
        texts = [strip_vocal(text) for text in tagged]
        # 발성 태그는 덩어리 전체에서 하나까지다 — 문단마다 웃으면 연기처럼 들린다
        first = next((n for n, (text, spoken) in enumerate(zip(texts, tagged)) if spoken != text), None)
        if first is not None:
            self._keep_vocal(texts[first], tagged[first])
        return texts

    async def _run_part(self, job: GenerationJob) -> SegmentSubmission | None:
        """덩어리의 둘째 문단부터 — 대본은 이미 쓰였고 검사도 끝났다. 합성만 한다."""
        texts = await job.block.wait()
        if texts is None or job.part >= len(texts):
            return None  # 덩어리를 쓰지 못했거나 문단이 계획보다 적게 나왔다
        script = Script(text=texts[job.part])
        job.script_chars = len(script.text)
        try:
            return await self._voice(job, script, time.time(), None)
        except _TtsFailed:
            return await self._fallback(job)

    async def _voice(self, job: GenerationJob, script: Script, started: float,
                     refs: list[str] | None = None) -> SegmentSubmission:
        # [5] TTS
        seg_id = new_id("seg")
        logger.info("SCRIPT %s [%s] %s", seg_id, job.corner_type, script.text)
        out_path = self.audio_dir / f"{seg_id}{self.tts.file_ext}"
        # 발성 태그가 든 글은 합성에만 쓴다. 대본을 고쳐 쓴 뒤(문장 빼기 등)에는 맞는 글이 없어 태그 없이 합성한다
        spoken = script.spoken or self._vocal.pop(script.text, None)
        now = time.time()
        voiced = script.text
        if spoken and getattr(self.tts, "vocal_tags", False):
            if now - self._last_vocal_at >= VOCAL_GAP_SEC:
                voiced, self._last_vocal_at = spoken, now
                self._log(job, "vocal", now, now, ",".join(VOCAL_TAG_NAMES.findall(spoken)) or "tag")
            else:
                self._log(job, "vocal", now, now, "skipped")
        try:
            duration_ms = await self._retry(
                job, "tts", lambda: self.tts.synthesize(voiced, out_path),
                hedge_after=tts_hedge_sec(self._longest_part(script.text)))
        except Exception as exc:
            logger.exception("TTS_FAILED %s %s", job.job_id, job.corner_type)
            raise _TtsFailed from exc
        self._log(job, "tts", started, time.time(), "ok")
        if job.material.track_ref:
            # 곡 소개 멘트 바로 뒤에는 곡이 나간다 — 끝 쉬는 시간과 TTS 끝 무음을 잘라 텀을 없앤다
            duration_ms = trim_trailing_silence(out_path) or duration_ms
        self._pending_air[seg_id] = script.text
        while len(self._pending_air) > _PENDING_AIR_MAX:  # 송출 통보가 없는 실행(로컬)에서 쌓이지 않게
            self._pending_air.pop(next(iter(self._pending_air)))

        # [6] 패키징
        return SegmentSubmission(
            id=seg_id,
            station_id=self.station_id,
            audio_ref=to_audio_ref(self.audio_root, out_path),
            duration_ms=duration_ms,
            corner_type=job.corner_type,
            kind=SegmentKind.FILLER if job.step == "filler" else SegmentKind.SPEECH,
            priority=job.priority,
            reorderable=job.reorderable,
            request_ref=refs[0] if refs else None,
            music_ref=job.material.track_ref,
            input_refs=list(refs or []),
            text=script.text,  # 청취 화면 자막 (#435) — 발성 태그가 든 voiced가 아니라 검사를 거친 대본
        )

    def _longest_part(self, text: str) -> str:
        """합성 시간을 정하는 글 — 나눠서 합성하면(CachedTts.parts) 가장 긴 조각이다."""
        parts = getattr(self.tts, "parts", None)
        return max(parts(text), key=len) if parts else text

    async def _fallback(self, job: GenerationJob) -> SegmentSubmission | None:
        """고정 filler 대본으로 대체한다. 여기서의 TTS 실패는 스케줄러까지 올라간다.

        곡 소개였다면 곡(music_ref)은 그대로 싣는다 — 백엔드는 이 멘트 뒤에 곡을 튼다.
        """
        job.provider_failed = True
        filler = GenerationJob(job_id=job.job_id, corner_type="filler", step="filler",
                               material=Material(track=job.material.track),
                               priority=job.priority)
        now = time.time()
        self._log(job, "fallback", now, now, "filler")
        prompt = build_prompt("filler", filler.material, self.profile)
        script = await self._fallback_llm.generate(prompt)
        self._recent.append(script.text)
        try:
            return await self._voice(filler, script, now)
        except _TtsFailed as exc:
            raise RuntimeError(f"filler 대체도 TTS에서 실패: {job.job_id}") from exc.__cause__

    async def _retry(self, job: GenerationJob, stage: str, call: Callable[[], Awaitable[T]],
                     *, hedge_after: float | None = None) -> T:
        """call을 부른다. 실패하면 한 번 더 부르고(_ATTEMPTS), 늦으면 기다리지 않고 둘째 호출을 겹쳐 보낸다.

        hedge_after초가 지나도 답이 없으면 같은 호출을 하나 더 보내고 먼저 성공한 것을 쓴다 (#340). 엔진은
        방송 30초 분량만 쌓아 두는데 호출 하나의 상한이 LLM 20초, TTS 30초라 — 실패한 뒤에야 다시 부르면 느린
        호출 하나가 그대로 무음이 된다 (2026-11-20 실제 방송: TTS가 30초에 실패하고 다시 부른 것까지 62초).
        - 호출 횟수의 상한은 그대로다(_ATTEMPTS). 겹쳐 보냈으면 실패해도 더 부르지 않는다.
        - 예비 호출은 단계마다 한 번에 하나만 나간다 — 제공자가 통째로 느릴 때 호출이 두 배로 불어나지 않게.
        - 늦은 쪽은 결과를 쓰기 전에 그만둔다(취소). 이미 나간 요청은 끊을 수 없어 끝까지 가고 비용도 든다.
        """
        tasks: dict[asyncio.Task, float] = {}

        def launch() -> None:
            tasks[asyncio.ensure_future(call())] = time.time()

        first = time.time()
        launch()
        launched, hedged, failed = 1, False, None
        try:
            while tasks:
                timeout = None
                if self._hedge and hedge_after is not None and launched < _ATTEMPTS:
                    timeout = max(0.0, first + hedge_after - time.time())
                done, _ = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if not done:  # 늦다
                    hedge_after = None  # 한 번만 본다
                    if stage in self._hedging:
                        continue
                    self._hedging.add(stage)
                    hedged = True
                    self._log(job, stage, first, time.time(), "hedge")
                    logger.warning("HEDGE %s %s %s %.1fs", stage, job.job_id, job.corner_type, time.time() - first)
                    launch()
                    launched += 1
                    continue
                for task in sorted(done, key=tasks.get):
                    started = tasks.pop(task)
                    exc = task.exception()
                    if exc is None:
                        return task.result()
                    self._log(job, stage, started, time.time(), "error")
                    failed = exc
                    if isinstance(exc, TtsQuotaError):  # 한도는 다시 불러도 같다 — 먼저 나간 호출만 기다린다
                        launched = _ATTEMPTS
                    elif launched < _ATTEMPTS:
                        logger.warning("RETRY %s %s %s: %r", stage, job.job_id, job.corner_type, exc)
                        launch()
                        launched += 1
            assert failed is not None
            raise failed
        finally:
            for task in tasks:
                task.cancel()
            if hedged:
                self._hedging.discard(stage)

    def _with_context(self, prompt: Prompt, *, plain: bool = False) -> Prompt:
        if not self._recent:
            return prompt
        worn = "" if plain else self._worn_note()
        # user가 아니라 system에 붙인다 — user는 코너 지시와 소재만 담는다.
        # 직전 대본은 사연을 인용할 수 있으므로 데이터 블록으로 넣는다 — 지연된 프롬프트 인젝션 대비
        recent = "\n".join(f"- {text}" for text in self._recent)
        return Prompt(
            system=(f"{prompt.system}\n\n직전에 한 멘트다. 아래로 갈수록 최근이고 마지막 줄이 방금 한 말이다. "
                    f"방금 한 말에 이어서 말하고, 같은 인사·표현·질문을 반복하지 않는다.\n"
                    f"{data_block(RECENT, recent)}{worn}"),
            user=prompt.user,
        )

    def _signature_note(self, job: GenerationJob) -> str:
        """입버릇 없이 SIGNATURE_GAP 멘트가 지났으면 이번 멘트에 하나 쓰라고 알린다 (#454).

        낭독(그대로 읽을 글이 있는 멘트)과 주관 금지 코너에는 알리지 않는다 — 입버릇을 넣을 자리가 아니다.
        채팅·사연·신청곡을 받는 멘트에도 알리지 않는다. 청취자의 말에 답하는 자리라 입버릇이 엉뚱하게 끼어든다 —
        메뚜기 시절 이야기를 한 채팅을 읽고 "무야호"라고 했다 (T-033). 차례는 지나가지 않고 DJ 혼자 말하는 다음 멘트로 넘어간다.
        """
        phrases = self.profile.signature_phrases
        m = job.material
        if (not phrases or job.plain or m.must_read is not None or m.quotes or m.mood or m.feature_ref
                or self._since_signature < SIGNATURE_GAP):
            return ""
        where = "이번 대본의 문단 가운데 한 곳에" if job.block is not None else "이번 멘트에"
        return (f"\n\n한동안 입버릇을 쓰지 않았다. {where} 입버릇({', '.join(phrases)}) 가운데 하나를 한 번 쓴다. "
                "앞 문장과 뜻이 이어지는 자리에 넣는다. 멘트의 마지막 문장에는 넣지 않는다.")

    def _worn_note(self) -> str:
        """방송에서 여러 번 쓴 구절을 알려 준다 — 직전 멘트 창에 없어도 되풀이하지 않게."""
        phrases = self._worn.worn()
        note = ""
        if phrases:
            note = ("\n\n아래는 오늘 방송에서 이미 여러 번 쓴 표현이다. 같은 표현을 다시 쓰지 않고 다른 말로 한다. "
                    "주제를 같은 구절로 다시 풀어 말하지 않는다. 곡 제목이나 청취자 글처럼 소재에 있는 말은 그대로 써도 된다.\n"
                    + data_block(WORN, "\n".join(f"- {p}" for p in phrases)))
        if words := self._worn.worn_words():
            # 낱말은 엔진이 정한 목록에서만 나온다(repeats.MOOD_WORDS) — 데이터 블록에 넣지 않아도 된다
            note += ("\n\n다음 낱말은 오늘 방송에서 이미 여러 번 썼다. 이번에는 쓰지 않는다(이 낱말로 시작하는 말도): "
                     + ", ".join(words) + ".")
        return note

    def _check_quote(self, job: GenerationJob, kind: str, chat: str, script: str, started: float,
                     request_ref: str) -> bool:
        """인용 검사 하나 — 판정과 함께 채팅·대본·일치 비율을 남긴다. 누락이 LLM이 건너뛴 것인지
        풀어 말한 것을 검사가 못 알아본 것인지는 대본을 읽어야 갈린다 (ENGINE_TUNING_LOG O-001)."""
        match = quote_match(chat, script)
        name = (job.material.extra.get("quote_names") or {}).get(request_ref)
        ok = quoted(chat, script, name) if kind in ("chat", "candidate") else read_aloud(chat, script)
        if not ok and kind == "candidate":  # 고른 글을 풀어서 받았으면 받은 것이다 — 되돌리면 또 받는다
            ok = mentioned(chat, script, job.material.extra.get("asked") or "")
        result = "ok" if ok else "unpicked" if kind == "candidate" else "missing"
        self.telemetry.log_quote(
            job_id=job.job_id, corner_type=job.corner_type, step=job.step,
            request_ref=request_ref,
            kind=kind, result=result, match=match, chat=chat, script=script, at=started)
        self._log(job, "quote", started, time.time(), result)
        return ok

    def _log(self, job: GenerationJob, stage: str, started: float, finished: float,
             result: str) -> None:
        request_ref = (job.material.quotes[0].request_id if job.material.quotes
                       else job.material.feature_ref)
        self.telemetry.log_stage(
            job_id=job.job_id, corner_type=job.corner_type, request_ref=request_ref,
            stage=stage, started_at=started, finished_at=finished, result=result,
        )


class _TtsFailed(Exception):
    """TTS가 재시도까지 실패 — 원인은 __cause__."""
