"""특수한 주제의 사실 — 작품·인물·사건을 가리키는 주제면 출처가 있는 사실을 모아 갈래 계획에 넣는다 (#451).

"원피스 보신 분들 있나요?", "손흥민 경기 보셨나요" 같은 주제에서 갈래 계획은 "확인할 수 없는 사실은 넣지 않는다"
규칙 때문에 사실 없이 짜였다 — 12개 주제의 계획 36개 중 32개에 구체적인 사실이 없었다. 사람이 가려 듣고 고른
12장에서는 그 멘트에 사실이 있느냐가 승부를 갈랐다 (가장 좋은 멘트 9/12에 사실, 가장 별로인 멘트 9/11에 없음).
LLM 기억으로 채우면 낡고(2025·2026년 일 0건) 세부를 지어낸다. 그래서 출처에서 가져온다 (ENGINE_TUNING_LOG T-031).

출처는 한국어 위키백과(CC BY-SA, 작품 속 설정·인물·이력)와 Tavily 검색(최근 소식)이다. Gemini 구글 검색 연결은
약관이 결과의 표시·수정·캐시를 막아 쓰지 않는다. 네이버 검색 API는 2026년 9월부터 AI 입력을 금지했다.

순서: 방송 LLM이 주제가 가리키는 대상과 검색어를 정한다(일상 주제면 여기서 끝) → 출처에서 글을 받는다 →
방송 LLM이 그 글에 적힌 사실만 고르고 근거 번호를 붙인다 → 번호가 없거나 L2에 걸린 문장은 버린다.
어느 단계가 실패해도 사실 없이 지금처럼 갈래를 짠다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ..domain import Prompt
from ..prompt_data import DATA_RULES, TOPIC, data_block

log = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
MAX_FACTS = 12  # 갈래 계획에 넣는 사실 수 상한 — 20분 방송의 갈래 둘에 앞·뒤로 고르게 넣고 남는다 [예시]
WIKI_CHARS = 6000  # 위키백과 본문에서 읽는 길이 — 앞부분에 개요·설정·인물이 있다 [예시]
TAVILY_RESULTS = 5  # 검색어 하나에 받는 결과 수 — 1크레딧(basic)이다
HTTP_TIMEOUT_SEC = 10.0
ENTITY_MAX_TOKENS = 400
PICK_MAX_TOKENS = 2500
SOURCE_DOCS = "출처 자료"  # 위키백과·검색에서 받은 글 — 외부 텍스트라 데이터로 넣는다
_JSON_RE = re.compile(r"[\[{].*[\]}]", re.DOTALL)
# 위키백과 본문 꼬리의 목록은 사실 재료가 아니다
_WIKI_TAIL = re.compile(r"\n==+ *(각주|참고 문헌|외부 링크|같이 보기|참고 자료|주석)[\s\S]*")
_DISAMBIGUATION = ("다음을 가리킨다", "동음이의")


@dataclass(frozen=True)
class Doc:
    source: str  # wiki | tavily
    title: str
    url: str
    text: str


@dataclass(frozen=True)
class Fact:
    text: str
    url: str
    title: str


@dataclass
class FactsResult:
    entity: str | None  # None이면 특정 대상이 없는 일상 주제 — 출처를 찾지 않았다
    facts: list[Fact] = field(default_factory=list)
    docs: list[Doc] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # 출처별 실패 — 다른 출처가 있으면 그것으로 간다
    dropped: int = 0  # 근거 번호가 없거나 안전 검사에 걸려 버린 문장 수


GetJson = Callable[[str, "dict | None", dict], dict]  # (주소, POST 본문 또는 None, 헤더) → JSON


def http_json(url: str, body: dict | None, headers: dict) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
        return json.load(resp)


class WikiSource:
    """한국어 위키백과 본문 — 대상 이름과 같은 문서가 있으면 그것을, 없으면 검색 첫 결과를 읽는다.

    위키미디어 정책상 자동 요청에는 연락처가 든 User-Agent가 있어야 한다.
    """

    name = "wiki"
    API = "https://ko.wikipedia.org/w/api.php"

    def __init__(self, contact: str, get: GetJson = http_json):
        self._headers = {"User-Agent": f"onAIr-radio/0.1 ({contact})"}
        self._get = get

    def fetch(self, entity: str, queries: list[str]) -> list[Doc]:
        doc = self._page(entity)
        if doc is None:
            hits = self._query({"action": "query", "list": "search", "srsearch": entity, "srlimit": 1})
            found = (hits.get("query") or {}).get("search") or []
            doc = self._page(found[0]["title"]) if found else None
        return [doc] if doc else []

    def _query(self, params: dict) -> dict:
        return self._get(self.API + "?" + urllib.parse.urlencode({**params, "format": "json"}), None, self._headers)

    def _page(self, title: str) -> Doc | None:
        pages = (self._query({"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1,
                              "titles": title}).get("query") or {}).get("pages") or {}
        page = next(iter(pages.values()), {})
        text = _WIKI_TAIL.sub("", page.get("extract") or "").strip()
        if "missing" in page or not text or any(mark in text[:300] for mark in _DISAMBIGUATION):
            return None
        name = page.get("title", title)
        return Doc(self.name, f"위키백과: {name}", "https://ko.wikipedia.org/wiki/" + urllib.parse.quote(name),
                   text[:WIKI_CHARS])


class TavilySource:
    """Tavily 검색 — 검색어마다 결과 몇 건의 요약 글. 최근 소식은 주로 여기서 온다."""

    name = "tavily"
    URL = "https://api.tavily.com/search"

    def __init__(self, api_key: str, get: GetJson = http_json):
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._get = get

    def fetch(self, entity: str, queries: list[str]) -> list[Doc]:
        docs = []
        for query in queries or [entity]:
            got = self._get(self.URL, {"query": query, "max_results": TAVILY_RESULTS, "search_depth": "basic"},
                            self._headers)
            docs += [Doc(self.name, r.get("title", ""), r.get("url", ""), r.get("content", ""))
                     for r in got.get("results") or [] if r.get("content")]
        return docs


ENTITY_MARKER = "사실 찾을 대상"  # 더미 LLM이 이 요청을 알아보지 못하면 사실 없이 간다
PICK_MARKER = "출처에서 사실 고르기"
_SYSTEM = "너는 라디오 방송의 자료 조사원이다.\n" + DATA_RULES


def entity_prompt(topic: str, today: str) -> Prompt:
    user = "\n".join([
        f"{ENTITY_MARKER}: 아래 라디오 주제가 특정 작품·인물·단체·사건·대회를 가리키는지 판단한다. 오늘은 {today}이다.",
        "- 가리키면 entity에 그 대상의 이름을 한국어 위키백과 문서 제목에 가깝게 적는다.",
        "- q_story에는 그 대상의 인물·설정·일화를 찾을 검색어를, q_news에는 최근 소식을 찾을 검색어를 적는다.",
        "- 날씨, 음식, 감정, 생활 습관, 계절처럼 특정 대상을 가리키지 않는 주제면 entity를 null로 둔다.",
        '- 출력은 JSON 하나만: {"entity": "이름" 또는 null, "q_story": "검색어", "q_news": "검색어"}',
        "", data_block(TOPIC, topic),
    ])
    return Prompt(system=_SYSTEM, user=user)


def pick_prompt(topic: str, docs: list[Doc], today: str) -> Prompt:
    listing = "\n\n".join(f"[{n}] {d.title}\n{d.text}" for n, d in enumerate(docs, 1))
    user = "\n".join([
        (f"{PICK_MARKER}: 라디오 DJ가 오늘 주제로 이야기할 때 쓸 사실을 아래 출처 자료에서 {MAX_FACTS}개 안팎 골라 "
         f"한 문장씩 적는다. 오늘은 {today}이다."),
        "- 자료에 적힌 내용만 쓴다. 자료에 없는 것은 쓰지 않는다. 주제와 상관없는 자료는 쓰지 않는다.",
        ("- 이야깃거리가 되는 사실을 고른다: 작품 속 인물·설정·명장면, 만든 사람과 뒷이야기, 기록과 일화, 최근 소식. "
         "판매량·순위처럼 숫자만 있는 사실은 두 개를 넘기지 않는다. 여러 자료에서 고르게 고른다."),
        "- 결말·반전·주요 인물의 죽음 같은 스포일러는 뺀다. 광고·홍보 문구는 사실로 보지 않는다.",
        "- 시간이 지나면 바뀌는 사실은 그 일이 있었던 때(연도나 달)를 함께 쓴다.",
        "- 문장마다 근거 자료 번호(src)를 붙인다.",
        '- 출력은 JSON 배열 하나만: [{"text": "사실 한 문장", "src": 번호}]',
        "", data_block(TOPIC, topic), data_block(SOURCE_DOCS, listing),
    ])
    return Prompt(system=_SYSTEM, user=user)


def _json(text: str):
    match = _JSON_RE.search(text or "")
    if not match:
        raise ValueError("JSON이 없습니다")
    return json.loads(match.group(0))


def parse_entity(text: str) -> tuple[str | None, list[str]]:
    data = _json(text)
    if not isinstance(data, dict):
        raise ValueError("entity 객체가 아닙니다")  # noqa: TRY004 — 호출자는 ValueError 하나로 받는다
    entity = data.get("entity")
    if not isinstance(entity, str) or not entity.strip():
        return None, []
    queries = [q.strip() for q in (data.get("q_story"), data.get("q_news")) if isinstance(q, str) and q.strip()]
    return entity.strip(), list(dict.fromkeys(queries))


def parse_facts(text: str, docs: list[Doc]) -> tuple[list[Fact], int]:
    """(근거 번호가 맞는 사실, 버린 수). 번호가 없거나 범위 밖이면 출처를 댈 수 없으니 버린다."""
    data = _json(text)
    if not isinstance(data, list):
        raise ValueError("사실 배열이 아닙니다")  # noqa: TRY004
    facts, dropped, seen = [], 0, set()
    for item in data:
        body = item.get("text") if isinstance(item, dict) else None
        src = item.get("src") if isinstance(item, dict) else None
        if isinstance(src, str) and src.strip().isdigit():
            src = int(src)
        if not isinstance(body, str) or not body.strip() or isinstance(src, bool) or not isinstance(src, int) \
                or not 1 <= src <= len(docs):
            dropped += 1
            continue
        body = " ".join(body.split())
        if body in seen:
            continue
        seen.add(body)
        doc = docs[src - 1]
        facts.append(Fact(body, doc.url, doc.title))
    return facts, dropped


class TopicFacts:
    """출처 묶음. 방송마다 gather()를 한 번 부른다 — 결과를 저장해 두지 않는다."""

    def __init__(self, sources: list, *, today: Callable[[], str] | None = None):
        self.sources = sources
        self._today = today or (lambda: datetime.now(KST).strftime("%Y년 %m월 %d일"))

    async def gather(self, llm, topic: str, violates: Callable[[str], object]) -> FactsResult:
        """LLM 장애(LlmError)·해석 실패(ValueError)는 그대로 올린다 — 받는 쪽이 사실 없이 간다."""
        today = self._today()
        entity, queries = parse_entity(await llm.complete(entity_prompt(topic, today),
                                                          max_tokens=ENTITY_MAX_TOKENS))
        if entity is None:
            return FactsResult(None)
        result = FactsResult(entity)
        got = await asyncio.gather(*(asyncio.to_thread(src.fetch, entity, queries) for src in self.sources),
                                   return_exceptions=True)
        for src, docs in zip(self.sources, got):
            if isinstance(docs, BaseException):
                log.warning("사실 출처 %s 실패: %r", src.name, docs)
                result.errors.append(f"{src.name}: {docs!r}"[:200])
            else:
                result.docs += docs
        if not result.docs:
            return result
        facts, dropped = parse_facts(await llm.complete(pick_prompt(topic, result.docs, today),
                                                        max_tokens=PICK_MAX_TOKENS), result.docs)
        safe = [f for f in facts if violates(f.text) is None]  # 방송에 나갈 말의 재료다 — 대본과 같은 L2
        result.facts = safe[:MAX_FACTS]
        result.dropped = dropped + len(facts) - len(safe)
        return result
