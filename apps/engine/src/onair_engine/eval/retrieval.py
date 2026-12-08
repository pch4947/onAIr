"""이야깃거리 검색(RAG) 평가셋 (onair-retrieval, #421) — 주제로 찾은 이야깃거리가 쓸 만한지 숫자로 잰다.

검색(inputs/talk_bank.py)은 호스트가 적은 오늘의 주제 한 줄로 이야깃거리를 찾아 갈래 계획에 참고 자료로 준다.
기준값(MIN_SCORE, PERSONA_BONUS)은 주제 7개를 눈으로 보고 정한 초기값이다 (ENGINE_TUNING_LOG T-017).
여기서는 질의 약 200개에 정답을 붙여 검색 방법과 기준값을 견준다. 운영 엔진의 동작은 바꾸지 않는다.

  onair-retrieval pool                 # 질의마다 여러 검색 방법의 상위 후보를 모은다 (임베딩 API)
  onair-retrieval label --votes 3      # LLM이 (주제, 이야깃거리)마다 0/1/2점 — 여러 번 받아 가운데 값
  onair-retrieval sample               # 사람이 채점할 표본 페이지 (label.html)
  onair-retrieval agree human.json     # 사람 채점과 LLM 채점의 일치도
  onair-retrieval score                # 검색 방법·기준값별 점수

정답을 7천 건 전부에 붙이지 않는다. 여러 방법이 상위에 올린 것만 모아 채점하고(풀링), 채점하지 않은 것은
관련 없음으로 본다 — 어느 방법도 찾지 못한 정답은 세지 못한다. 그래서 성격이 다른 방법(뜻으로 찾는 임베딩,
글자로 찾는 BM25)을 함께 풀에 넣는다.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import random
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..domain import Prompt
from ..inputs.talk_bank import (
    COMMON,
    MIN_SCORE,
    PERSONA_BONUS,
    BankItem,
    _VectorCache,
    load_items,
    load_personas,
)
from ..main import load_env
from ..pipeline.embed import GEMINI_BATCH, Embedder, GeminiEmbedder, Vector, dot
from ..pipeline.llm import GeminiLlmClient, LlmError

EVAL_DIR = Path("config/talk_bank_eval")
BANK_DIR = Path("config/talk_bank")
WORK_DIR = Path("var/talk_bank_eval")
KINDS = ("exact", "paraphrase", "partial", "absent")
K = 12  # 갈래 계획이 받는 참고 이야깃거리의 최대 수 (topic_plan.MAX_REFERENCES)
POOL_DEPTH = 20  # 방법마다 전체에서 이만큼씩 풀에 넣는다
LABEL_BATCH = 20  # LLM 한 번에 채점하는 이야깃거리 수
QUERY_MARK = "\x00query\n"  # 벡터 캐시에서 질의(RETRIEVAL_QUERY)를 문서와 가른다


@dataclass(frozen=True)
class Query:
    id: str
    text: str
    kind: str
    theme: str = ""  # paraphrase가 바꿔 쓴 큰 주제


def query_half(q: Query) -> str:
    """질의를 반으로 — 데이터셋을 고칠 때(새 주제 고르기)는 dev만 보고, 효과는 test로 잰다."""
    return "dev" if int(hashlib.sha1(f"split:{q.id}".encode()).hexdigest(), 16) % 2 == 0 else "test"


def query_id(text: str) -> str:
    return "q" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def load_queries(path: Path) -> list[Query]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    queries = []
    for kind in KINDS:
        for entry in raw.get(kind) or []:
            text, theme = (entry["text"], entry.get("theme", "")) if isinstance(entry, dict) else (entry, "")
            queries.append(Query(query_id(text), text, kind, theme))
    ids = Counter(q.id for q in queries)
    if dup := [q.text for q in queries if ids[q.id] > 1]:
        raise ValueError(f"질의가 겹친다: {dup}")
    return queries


# ---------------------------------------------------------------- 검색 방법

def tokens(text: str) -> list[str]:
    """한국어 BM25용 토막 — 낱말마다 글자 두 개 묶음. 형태소 분석기 없이 조사가 붙어도 겹치게 한다."""
    out = []
    for word in re.findall(r"[0-9A-Za-z가-힣]+", text.lower()):
        out += [word] if len(word) < 2 else [word[i:i + 2] for i in range(len(word) - 1)]
    return out


class Bm25:
    def __init__(self, items: list[BankItem], k1: float = 1.2, b: float = 0.75):
        self.items = items
        self._docs = [Counter(tokens(item.text())) for item in items]
        self._len = [sum(d.values()) for d in self._docs]
        self._avg = sum(self._len) / max(1, len(self._len))
        df = Counter(t for d in self._docs for t in d)
        n = len(items)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query: str) -> dict[str, float]:
        q = set(tokens(query))
        out = {}
        for item, doc, length in zip(self.items, self._docs, self._len, strict=True):
            s = 0.0
            for t in q:
                if f := doc.get(t):
                    s += self._idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * length / self._avg))
            if s:
                out[item.id] = s
        return out


def slice_items(items: list[BankItem], persona: str) -> list[BankItem]:
    """방송 하나가 찾는 범위 — 가장 닮은 프리셋의 이야깃거리와 공통 이야깃거리 (TalkBank.search와 같다)."""
    return [item for item in items if item.persona in (persona, COMMON)]


def rank_slice(scores: dict[str, float], items: list[BankItem], persona: str, *,
               bonus: float = PERSONA_BONUS, min_score: float | None = None, k: int = K) -> list[tuple[str, float]]:
    """TalkBank.search의 순위 매기기 — 기준값 아래는 버리고, 닮은 프리셋 것에 보너스를 얹어 가까운 순 k개.

    min_score가 None이면 버리지 않는다 (순위만 볼 때). 돌려주는 점수는 보너스를 뺀 유사도다.
    """
    ranked = []
    for item in slice_items(items, persona):
        score = scores.get(item.id)
        if score is None or (min_score is not None and score < min_score):
            continue
        ranked.append((score + (bonus if item.persona == persona else 0.0), item.id, score))
    ranked.sort(key=lambda r: -r[0])
    return [(item_id, score) for _, item_id, score in ranked[:k]]


def top(scores: dict[str, float], n: int) -> list[str]:
    return [item_id for item_id, _ in sorted(scores.items(), key=lambda p: -p[1])[:n]]


def rrf(*rankings: list[str], c: int = 60) -> dict[str, float]:
    """순위 섞기(reciprocal rank fusion) — 점수의 크기가 다른 방법을 순위만으로 합친다."""
    out: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, item_id in enumerate(ranking):
            out[item_id] += 1 / (c + rank + 1)
    return dict(out)


class Dense:
    """한 임베딩 모델로 이야깃거리와 질의의 벡터를 준비한다. 벡터는 sqlite에 캐시해 다시 부르지 않는다."""

    def __init__(self, embedder: Embedder, cache: Path):
        self.embedder = embedder
        self._cache = _VectorCache(cache, embedder.name)
        self.docs: dict[str, Vector] = {}  # 이야깃거리 id → 벡터
        self.queries: dict[str, Vector] = {}  # 질의 글 → 벡터

    async def prepare(self, items: list[BankItem], queries: list[str]) -> int:
        texts = list(dict.fromkeys(item.text() for item in items))
        made = await self._fill(texts, query=False)
        vectors = self._cache.get(texts)
        self.docs = {item.id: vectors[item.text()] for item in items}
        marked = [QUERY_MARK + q for q in queries]
        made += await self._fill(marked, query=True)
        qv = self._cache.get(marked)
        self.queries = {q: qv[QUERY_MARK + q] for q in queries}
        return made

    async def _fill(self, texts: list[str], *, query: bool) -> int:
        have = self._cache.get(texts)
        missing = [t for t in texts if t not in have]
        for start in range(0, len(missing), GEMINI_BATCH):
            chunk = missing[start:start + GEMINI_BATCH]
            plain = [t.removeprefix(QUERY_MARK) for t in chunk]
            self._cache.put(dict(zip(chunk, await self.embedder.embed(plain, query=query), strict=True)))
        return len(missing)

    def scores(self, query: str) -> dict[str, float]:
        qv = self.queries[query]
        return {item_id: dot(qv, vec) for item_id, vec in self.docs.items()}


# ---------------------------------------------------------------- 풀링

async def pool(args: argparse.Namespace) -> int:
    queries = load_queries(args.dir / "queries.yaml")
    items = [i for i in load_items(args.bank) if i.format == args.format]
    personas = sorted(load_personas(args.bank))
    methods = await prepare_methods(args, items, [q.text for q in queries])
    out = args.dir / f"pool.{args.format}.jsonl"
    sizes = []
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for q in queries:
            got: list[str] = []
            for name, scores in method_scores(methods, q.text).items():
                got += top(scores, args.depth)
                if name == "dense768":  # 운영 검색이 실제로 내놓는 것 — 프리셋마다 기준값 없이 상위 K개
                    for p in personas:
                        got += [i for i, _ in rank_slice(scores, items, p, min_score=None)]
            ids = list(dict.fromkeys(got))
            sizes.append(len(ids))
            f.write(json.dumps({"qid": q.id, "text": q.text, "kind": q.kind, "items": ids}, ensure_ascii=False) + "\n")
    print(f"{out}: 질의 {len(queries)}개, 후보 {sum(sizes)}쌍 (질의당 {min(sizes)}~{max(sizes)}, 평균 {sum(sizes) / len(sizes):.0f})")
    return 0


async def prepare_methods(args, items: list[BankItem], queries: list[str]) -> dict:
    load_env()
    methods: dict = {"bm25": Bm25(items)}
    for dim in args.dims:
        dense = Dense(GeminiEmbedder(dim=dim), args.cache if dim == 768 else args.work / f"vectors-{dim}.sqlite")
        made = await dense.prepare(items, queries)
        print(f"임베딩 {dim}차원: 새로 만든 벡터 {made}건", file=sys.stderr)
        methods[f"dense{dim}"] = dense
    return methods


def method_scores(methods: dict, query: str) -> dict[str, dict[str, float]]:
    return {name: m.scores(query) for name, m in methods.items()}


# ---------------------------------------------------------------- LLM 채점

LABEL_SYSTEM = """라디오 방송의 참고 자료를 채점한다.

DJ는 호스트가 적은 "오늘의 주제" 한 줄로 방송을 한다. 방송 전에 이야깃거리 데이터셋에서 자료를 찾아,
그 주제로 이야기할 갈래(한 꼭지씩 풀 이야기)를 짜는 데 참고한다. 자료 하나하나가 이 주제의 방송에
얼마나 쓸 만한지 0, 1, 2로 매긴다.

2 — 이 주제의 방송에서 거의 그대로 한 꼭지로 쓸 수 있다. 이야기의 중심이 주제 안에 있다.
1 — 주제와 이어지는 데가 있지만, 쓰려면 이야기의 중심을 주제 쪽으로 옮겨야 한다. 또는 주제의 한 귀퉁이에만 닿는다.
0 — 주제와 상관없다. 낱말 몇 개만 겹치고 이야기는 다른 곳을 향하는 것도 0이다.

- 주제가 질문이나 인사처럼 적혀 있어도 그 말로 방송을 한다고 보고 매긴다.
- 자료의 재미나 글솜씨는 보지 않는다. 주제에 맞는지만 본다.
- 자료마다 따로 매긴다. 다른 자료와 견주어 순위를 매기지 않는다.

JSON 하나만 답한다: {"grades": {"1": 0, "2": 2, ...}} — 자료 번호마다 점수 하나."""


# v2 (2026-12-07): 사람 채점(dev 절반)과 v1이 어긋난 곳 두 가지를 옮겼다 — 주제 안의 갈림·요령을 1점에 두던 것,
# 주제를 품는 넓은 범주나 옆 주제를 1점으로 쳐 주던 것. 예시는 dev 쪽 쌍에서만 가져왔다 (ENGINE_TUNING_LOG T-029).
LABEL_SYSTEM_V2 = """라디오 방송의 참고 자료를 채점한다.

DJ는 호스트가 적은 "오늘의 주제" 한 줄로 방송을 한다. 방송 전에 이야깃거리 데이터셋에서 자료를 찾아,
그 주제로 이야기할 갈래(한 꼭지씩 풀 이야기)를 짜는 데 참고한다. 자료 하나하나가 이 주제의 방송에
쓸 만한지 0, 1, 2로 매긴다.

먼저 자료의 중심을 잡는다 — 제목과 첫 줄이 가리키는 장면, 선택, 요령, 변화가 무엇에 관한 것인가.
그다음 그 중심이 오늘 주제 안에서 일어나는 일인지 본다.

2 — 중심이 주제 안에서 일어나는 일이다. 청취자가 듣고 "오늘 주제 얘기구나" 한다.
    자료의 꼴은 따지지 않는다. "A파 대 B파" 같은 갈림이나 사람마다의 요령도 주제 안의 선택이면 2다.
    예: 주제 "명절"에 "꽉 막힌 길을 뚫고 가는 귀성파 대 빈 도시에 남는 잔류파" → 2
    예: 주제 "미루는 습관"에 "설거지를 바로 하는 사람 대 싱크대에 모아 두는 사람" → 2
0 — 중심이 주제 밖에 있다. 다음은 모두 0이다.
    - 주제를 품는 더 넓은 범주의 이야기 (주제가 그 범주의 한 예로만 스친다)
      예: 주제 "골프 입문"에 "새로 시작한 취미의 장비를 메고 출근하는 사람" → 0
    - 주제 옆의 다른 주제
      예: 주제 "기후 변화와 환경"에 "이불 빨래를 마친 날 갑자기 뜬 황사 예보" → 0
    - 주제의 낱말이나 분위기가 배경으로만 나오는 이야기
1 — 중심의 일부만 주제 안이고 나머지는 주제 밖일 때만 쓴다. 망설여진다고 1을 주지 않는다 — 0과 2 중
    더 가까운 쪽을 고른다.

- 주제가 질문이나 인사처럼 적혀 있어도 그 말로 방송을 한다고 보고 매긴다.
- 자료의 재미나 글솜씨는 보지 않는다. 주제에 맞는지만 본다.
- 자료마다 따로 매긴다. 다른 자료와 견주어 순위를 매기지 않는다.

JSON 하나만 답한다: {"grades": {"1": 0, "2": 2, ...}} — 자료 번호마다 점수 하나."""

RUBRICS = {"v1": LABEL_SYSTEM, "v2": LABEL_SYSTEM_V2}


def labels_path(args: argparse.Namespace) -> Path:
    """채점 기준마다 따로 — v1은 예전 이름을 그대로 쓴다."""
    suffix = "" if args.rubric == "v1" else f".{args.rubric}"
    return args.dir / f"labels.{args.format}{suffix}.jsonl"


def judge_tag(args: argparse.Namespace) -> str:
    """판정 원본에서 채점 모델과 기준을 가른다 — v1은 예전 값(모델 이름만)을 그대로 쓴다."""
    return args.model if args.rubric == "v1" else f"{args.model}+{args.rubric}"


def label_prompt(query: str, batch: list[BankItem], system: str = LABEL_SYSTEM) -> Prompt:
    lines = [f"오늘의 주제: {query}", "", "자료:"]
    for n, item in enumerate(batch, 1):
        lines.append(f"[{n}] {item.title}")
        lines += [f"  - {p}" for p in item.points]
    return Prompt(system, "\n".join(lines))


_GRADES_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_grades(text: str, n: int) -> dict[int, int]:
    m = _GRADES_RE.search(text)
    if not m:
        raise ValueError("JSON이 없다")
    grades = json.loads(m.group(0)).get("grades", {})
    out = {int(k): int(v) for k, v in grades.items() if str(k).isdigit() and int(v) in (0, 1, 2)}
    if set(out) != set(range(1, n + 1)):
        raise ValueError(f"번호가 빠졌다: {sorted(set(range(1, n + 1)) - set(out))}")
    return out


async def label(args: argparse.Namespace) -> int:
    load_env()
    queries = {q.id: q for q in load_queries(args.dir / "queries.yaml")}
    items = {i.id: i for i in load_items(args.bank)}
    pooled = [json.loads(line) for line in (args.dir / f"pool.{args.format}.jsonl").read_text(encoding="utf-8").splitlines()]
    pooled = [p for p in pooled if p["qid"] in queries][:args.limit or None]
    if args.new_only and labels_path(args).exists():  # 데이터셋을 늘린 뒤 — 아직 정답이 없는 쌍만 채점한다
        have = load_labels(labels_path(args))
        pooled = [{**p, "items": [i for i in p["items"] if i not in have.get(p["qid"], {})]} for p in pooled]
        pooled = [p for p in pooled if p["items"]]
    if args.only:  # 사람이 채점한 쌍만 — 기준을 고친 뒤 사람과의 일치도를 싸게 먼저 본다
        keep = {(h["qid"], h["item"]) for path in args.only for h in json.loads(Path(path).read_text(encoding="utf-8"))}
        pooled = [{**p, "items": [i for i in p["items"] if (p["qid"], i) in keep]} for p in pooled]
        pooled = [p for p in pooled if p["items"]]
    args.work.mkdir(parents=True, exist_ok=True)
    votes_path = args.work / f"votes.{args.format}.jsonl"
    done = set()
    want = {p["qid"]: p["items"] for p in pooled}
    if votes_path.exists():
        for line in votes_path.read_text(encoding="utf-8").splitlines():
            v = json.loads(line)
            if v.get("model") == judge_tag(args) and set(v["grades"]) >= set(want.get(v["qid"], ())):
                done.add((v["qid"], v["vote"]))
    jobs = [(p, vote) for p in pooled for vote in range(args.votes) if (p["qid"], vote) not in done]
    print(f"채점할 것: 질의 {len(pooled)}개 × {args.votes}번 중 {len(jobs)}개 남음 ({judge_tag(args)})", file=sys.stderr)
    llm = GeminiLlmClient(args.model, temperature=args.temperature, timeout=300.0, thinking_budget=None)
    sem = asyncio.Semaphore(args.parallel)
    lock = asyncio.Lock()
    failed = 0
    started = time.monotonic()

    async def one(p: dict, vote: int) -> None:
        nonlocal failed
        ids = list(p["items"])
        random.Random(f"{p['qid']}:{vote}").shuffle(ids)  # 판정마다 순서를 바꿔 자리 편향을 흩는다
        grades: dict[str, int] = {}
        for start in range(0, len(ids), LABEL_BATCH):
            batch = [items[i] for i in ids[start:start + LABEL_BATCH]]
            for attempt in range(3):
                try:
                    async with sem:
                        text = await llm.complete(label_prompt(queries[p["qid"]].text, batch, RUBRICS[args.rubric]),
                                                 max_tokens=8000)
                    got = parse_grades(text, len(batch))
                    break
                except (LlmError, ValueError, json.JSONDecodeError) as exc:
                    if attempt == 2:
                        failed += 1
                        print(f"실패 {p['qid']} 판정 {vote}: {exc!r:.200}", file=sys.stderr)
                        return
            grades.update({item.id: got[n] for n, item in enumerate(batch, 1)})
        async with lock:
            with votes_path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"qid": p["qid"], "vote": vote, "model": judge_tag(args), "grades": grades}) + "\n")

    await asyncio.gather(*(one(p, vote) for p, vote in jobs))
    cost = (llm.usage["in"] * args.price_in + llm.usage["out"] * args.price_out) / 1_000_000
    print(f"끝: {time.monotonic() - started:.0f}초, 실패 {failed}, 토큰 입력 {llm.usage['in']:,} 출력 {llm.usage['out']:,}"
          f" (약 ${cost:.2f})", file=sys.stderr)
    write_labels(args)
    return 1 if failed else 0


def write_labels(args: argparse.Namespace) -> None:
    """판정을 모아 정답을 정한다 — 가운데 값. 판정이 하나뿐인 쌍은 그대로 쓴다."""
    votes: dict[tuple[str, str], list[int]] = defaultdict(list)
    for line in (args.work / f"votes.{args.format}.jsonl").read_text(encoding="utf-8").splitlines():
        v = json.loads(line)
        if v.get("model") == judge_tag(args):
            for item_id, g in v["grades"].items():
                votes[(v["qid"], item_id)].append(g)
    out = labels_path(args)
    rows = sorted(votes.items())
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for (qid, item_id), gs in rows:
            f.write(json.dumps({"qid": qid, "item": item_id, "grade": sorted(gs)[len(gs) // 2], "votes": gs}) + "\n")
    multi = [gs for _, gs in rows if len(gs) > 1]
    same = sum(len(set(gs)) == 1 for gs in multi)
    dist = Counter(sorted(gs)[len(gs) // 2] for _, gs in rows)
    print(f"{out}: {len(rows)}쌍 (0점 {dist[0]}, 1점 {dist[1]}, 2점 {dist[2]})"
          + (f", 판정이 모두 같은 쌍 {same}/{len(multi)} ({same / len(multi):.0%})" if multi else ""))


def load_labels(path: Path) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = defaultdict(dict)
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        out[row["qid"]][row["item"]] = row["grade"]
    return out


# ---------------------------------------------------------------- 사람 채점

def stratum(row: dict) -> tuple[int, bool]:
    """사람 채점을 전체로 넓힐 때의 층 — LLM 점수와 세 판정이 모두 같았는가.

    판정이 갈린 쌍은 전체의 12%뿐이지만 사람과 어긋나기 쉽다. 층마다 따로 재고 전체에서의 크기로 가중한다.
    """
    return row["grade"], len(set(row["votes"])) == 1


def sample(args: argparse.Namespace) -> int:
    """사람이 채점할 표본 — 층(LLM 점수 × 판정 일치)마다 같은 수를, 층 안에서는 질의 갈래가 고루 섞이게 뽑는다.

    0점이 압도적으로 많아 그냥 뽑으면 1·2점이 거의 안 들어온다. 그래서 층마다 같은 수를 뽑고, 일치도를 낼 때
    층의 크기로 가중한다 (agree). 이미 채점한 쌍(--exclude)은 다시 뽑지 않는다.
    """
    queries = {q.id: q for q in load_queries(args.dir / "queries.yaml")}
    items = {i.id: i for i in load_items(args.bank)}
    rows = [json.loads(line) for line in labels_path(args).read_text(encoding="utf-8").splitlines()]
    seen = {(h["qid"], h["item"]) for path in args.exclude for h in json.loads(Path(path).read_text(encoding="utf-8"))}
    rng = random.Random(args.seed)
    rng.shuffle(rows)
    cells: dict[tuple[int, bool], dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        fresh = row["qid"] in queries and (row["qid"], row["item"]) not in seen
        if fresh and (args.unanimous == "any" or stratum(row)[1] == (args.unanimous == "yes")):
            cells[stratum(row)][queries[row["qid"]].kind].append(row)
    per = max(1, args.n // len(cells))
    picked: list[dict] = []
    for by_kind in cells.values():
        got: list[dict] = []
        while len(got) < per and any(by_kind.values()):  # 갈래를 돌아가며 하나씩
            for kind in KINDS:
                if by_kind.get(kind) and len(got) < per:
                    got.append(by_kind[kind].pop())
        picked += got
    rng.shuffle(picked)
    pairs = [{"qid": r["qid"], "item": r["item"], "query": queries[r["qid"]].text,
              "title": items[r["item"]].title, "points": list(items[r["item"]].points)} for r in picked]
    out = args.work / args.out
    args.work.mkdir(parents=True, exist_ok=True)
    out.write_text(LABEL_PAGE.replace("__PAIRS__", json.dumps(pairs, ensure_ascii=False))
                   .replace("__SYSTEM__", json.dumps(RUBRICS[args.rubric].split("JSON 하나만")[0].strip(), ensure_ascii=False)),
                   encoding="utf-8", newline="\n")
    print(f"{out}: {len(pairs)}쌍 (층 {len(cells)}개 × 최대 {per})")
    return 0


def weighted_kappa(a: list[int], b: list[int], n: int = 3, weights: list[float] | None = None) -> float:
    """가중 카파(제곱 가중) — 0점과 2점이 갈린 것을 0점과 1점이 갈린 것보다 무겁게 친다.

    weights는 쌍마다의 무게 — 층별로 뽑은 표본을 전체 크기로 넓힐 때 쓴다.
    """
    weights = weights or [1.0] * len(a)
    total = sum(weights)
    obs = [[0.0] * n for _ in range(n)]
    for x, y, w in zip(a, b, weights, strict=True):
        obs[x][y] += w
    ra = [sum(obs[i]) for i in range(n)]
    rb = [sum(obs[i][j] for i in range(n)) for j in range(n)]
    w = [[(i - j) ** 2 / (n - 1) ** 2 for j in range(n)] for i in range(n)]
    o = sum(w[i][j] * obs[i][j] for i in range(n) for j in range(n)) / total
    e = sum(w[i][j] * ra[i] * rb[j] for i in range(n) for j in range(n)) / total ** 2
    return 1 - o / e if e else 1.0


def half(key: tuple[str, str]) -> str:
    """사람 채점을 반으로 — 채점 기준을 고칠 때는 dev만 보고, 고친 기준은 test로 잰다."""
    return "dev" if int(hashlib.sha1(f"{key[0]}:{key[1]}".encode()).hexdigest(), 16) % 2 == 0 else "test"


def agree(args: argparse.Namespace) -> int:
    """사람 채점과 LLM 정답의 일치도 — 표본 그대로와, 층의 크기로 가중해 전체로 넓힌 값."""
    def read(path: Path) -> dict[tuple[str, str], dict]:
        return {(r["qid"], r["item"]): r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}

    # 층은 표본을 뽑은 정답(v1)으로 정하고, 견주는 점수는 지금 기준(--rubric)의 정답에서 꺼낸다
    rows = read(labels_path(argparse.Namespace(**{**vars(args), "rubric": args.strata_from})))
    graded = read(labels_path(args))
    human: dict[tuple[str, str], int] = {}
    for path in args.human:
        for h in json.loads(Path(path).read_text(encoding="utf-8")):
            if (h["qid"], h["item"]) in rows and (h["qid"], h["item"]) in graded:
                human[(h["qid"], h["item"])] = h["grade"]
    if args.half != "all":  # 기준을 고칠 때 본 절반(dev)과 보지 않은 절반(test)
        human = {k: g for k, g in human.items() if half(k) == args.half}
    population = Counter(stratum(r) for r in rows.values())
    sampled = Counter(stratum(rows[key]) for key in human)
    pairs = [(g, graded[key]["grade"], population[stratum(rows[key])] / sampled[stratum(rows[key])])
             for key, g in human.items()]
    covered = sum(population[s] for s in sampled)

    def rates(ws: list[float]) -> list[str]:
        total = sum(ws)
        same = lambda f: sum(w for (h, lv, _), w in zip(pairs, ws, strict=True) if f(h, lv)) / total
        return [f"{same(lambda h, lv: h == lv):.0%}",
                f"{weighted_kappa([p[0] for p in pairs], [p[1] for p in pairs], weights=ws):.2f}",
                f"{same(lambda h, lv: (h == 2) == (lv == 2)):.0%}",
                f"{same(lambda h, lv: (h >= 1) == (lv >= 1)):.0%}"]

    lines = [f"사람 대 LLM: {len(pairs)}쌍 — 층 {len(sampled)}개가 전체 {len(rows)}쌍 중 {covered}쌍({covered / len(rows):.0%})을 덮는다",
             "", "| | 점수가 같음 | 가중 카파 | 2점인가가 같음 | 1점 이상인가가 같음 |", "|---|---|---|---|---|",
             "| 표본 그대로 | " + " | ".join(rates([1.0] * len(pairs))) + " |",
             f"| 전체로 넓힘 (층 크기로 가중{'' if covered == len(rows) else ', 덮은 층만 — 아직 믿지 않는다'}) | "
             + " | ".join(rates([p[2] for p in pairs])) + " |",
             "", "| 층 (LLM 점수, 판정) | 전체 | 표본 | 점수가 같음 | 사람 평균 |", "|---|---|---|---|---|"]
    for s in sorted(population):
        got = [(h, lv) for (h, lv, _), key in zip(pairs, human, strict=True) if stratum(rows[key]) == s]
        lines.append(f"| {s[0]}점, {'일치' if s[1] else '갈림'} | {population[s]} | {len(got)} | "
                     + (f"{sum(h == lv for h, lv in got) / len(got):.0%} | {sum(h for h, _ in got) / len(got):.2f} |"
                        if got else "- | - |"))
    lines += ["", "| 사람 \\ LLM (표본) | 0 | 1 | 2 |", "|---|---|---|---|"]
    c = Counter((h, lv) for h, lv, _ in pairs)
    lines += [f"| {h} | {c[(h, 0)]} | {c[(h, 1)]} | {c[(h, 2)]} |" for h in range(3)]
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------- 점수

def dcg(gains: list[int]) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))


def metrics(returned: list[str], grades: dict[str, int], pool_ids: list[str], k: int = K) -> dict:
    """한 질의·한 범위의 점수. grades에 없는 것은 0점(관련 없음)으로 본다."""
    got = [grades.get(i, 0) for i in returned[:k]]
    ideal = sorted((grades.get(i, 0) for i in pool_ids), reverse=True)[:k]
    strict = sum(1 for i in pool_ids if grades.get(i, 0) == 2)
    return {
        "n": len(got),
        "relevant": strict,
        "any": sum(1 for i in pool_ids if grades.get(i, 0) >= 1),
        "recall": sum(g == 2 for g in got) / min(strict, k) if strict else None,
        "ndcg": dcg(got) / dcg(ideal) if dcg(ideal) else None,
        "precision": sum(g >= 1 for g in got) / len(got) if got else None,
        "junk": sum(g == 0 for g in got),
    }


def mean(xs) -> float | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


async def score(args: argparse.Namespace) -> int:
    queries = load_queries(args.dir / "queries.yaml")
    items = [i for i in load_items(args.bank) if i.format == args.format]
    personas = sorted(load_personas(args.bank))
    labels = load_labels(labels_path(args))
    queries = [q for q in queries if q.id in labels and args.half in ("all", query_half(q))]
    methods = await prepare_methods(args, items, [q.text for q in queries])
    all_scores = {q.id: method_scores(methods, q.text) for q in queries}
    slices = {p: [i.id for i in slice_items(items, p)] for p in personas}

    def run(name: str, fn) -> dict:
        """fn(scores, persona) → 돌려줄 id 목록. 질의 × 프리셋마다 잰다."""
        per_query = []
        for q in queries:
            rows = [metrics(fn(all_scores[q.id], p), labels[q.id], [i for i in slices[p] if i in labels[q.id]])
                    for p in personas]
            per_query.append((q, rows))
        return {"name": name, "rows": per_query}

    def ranked(method: str, min_score: float | None, bonus: float = PERSONA_BONUS):
        return lambda s, p: [i for i, _ in rank_slice(s[method], items, p, min_score=min_score, bonus=bonus)]

    def fused(s, p):
        both = rrf(top(s["dense768"], 200), top(s["bm25"], 200))
        return [i for i, _ in rank_slice(both, items, p, bonus=0.0, min_score=None)]

    runs = [
        run(f"운영 (768차원, 기준값 {MIN_SCORE})", ranked("dense768", MIN_SCORE)),
        run("768차원, 기준값 없음", ranked("dense768", None)),
        run("BM25", ranked("bm25", None, bonus=0.0)),
        run("768차원 + BM25 (RRF)", fused),
    ]
    if "dense3072" in methods:
        runs.append(run("3072차원, 기준값 없음", ranked("dense3072", None)))
    report = [f"# 이야깃거리 검색 점수 ({args.format}, 질의 {len(queries)}개 × 프리셋 {len(personas)}개)", "",
              f"- 상위 {K}개를 본다. 재현율은 2점(바로 쓸 수 있음)을 상위 {K}개에 얼마나 담았나,",
              "  nDCG는 좋은 것을 위에 올렸나(0·1·2점), 정확도는 돌려준 것 중 1점 이상의 비율이다.",
              "- '빈손 정답'은 1점 이상인 것이 하나도 없는 질의·프리셋에서 아무것도 돌려주지 않은 비율이다.",
              "", "| 방법 | 재현율@12 | nDCG@12 | 정확도 | 돌려준 수 | 0점이 섞인 수 | 빈손 정답 |", "|---|---|---|---|---|---|---|"]
    for r in runs:
        flat = [m for _, rows in r["rows"] for m in rows]
        empty = [m for m in flat if m["any"] == 0]
        report.append(f"| {r['name']} | {fmt(mean(m['recall'] for m in flat))} | {fmt(mean(m['ndcg'] for m in flat))} | "
                      f"{fmt(mean(m['precision'] for m in flat))} | {mean(m['n'] for m in flat):.1f} | "
                      f"{mean(m['junk'] for m in flat):.1f} | "
                      + (f"{sum(m['n'] == 0 for m in empty) / len(empty):.0%} ({len(empty)})" if empty else "-") + " |")
    report += ["", "## 질의 갈래별 (재현율@12 · nDCG@12)", "", "| 방법 | " + " | ".join(KINDS) + " |",
               "|---|" + "---|" * len(KINDS)]
    for r in runs:
        cells = []
        for kind in KINDS:
            flat = [m for q, rows in r["rows"] if q.kind == kind for m in rows]
            cells.append(f"{fmt(mean(m['recall'] for m in flat))} · {fmt(mean(m['ndcg'] for m in flat))}")
        report.append(f"| {r['name']} | " + " | ".join(cells) + " |")
    report += ["", "## 기준값에 따라 (768차원, 프리셋 보너스 그대로)", "",
               "| 기준값 | 재현율@12 | 정확도 | 돌려준 수 | 0점이 섞인 수 | 빈손 정답 |", "|---|---|---|---|---|---|"]
    for t in [x / 100 for x in range(58, 77)]:
        flat = [m for _, rows in run("", ranked("dense768", t))["rows"] for m in rows]
        empty = [m for m in flat if m["any"] == 0]
        report.append(f"| {t:.2f}{' (운영)' if abs(t - MIN_SCORE) < 1e-9 else ''} | {fmt(mean(m['recall'] for m in flat))} | "
                      f"{fmt(mean(m['precision'] for m in flat))} | {mean(m['n'] for m in flat):.1f} | "
                      f"{mean(m['junk'] for m in flat):.1f} | "
                      + (f"{sum(m['n'] == 0 for m in empty) / len(empty):.0%}" if empty else "-") + " |")
    text = "\n".join(report) + "\n"
    args.work.mkdir(parents=True, exist_ok=True)
    (args.work / f"score.{args.format}.md").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


def fmt(x: float | None) -> str:
    return "-" if x is None else f"{x:.3f}"


# ---------------------------------------------------------------- 데이터셋끼리 견주기

def human_rates(args: argparse.Namespace) -> tuple[dict, dict]:
    """v1 정답의 층(LLM 점수 × 판정 일치)마다 사람이 1점 이상·2점을 준 비율 — LLM 정답을 사람 기준으로 옮긴다."""
    v1 = {(r["qid"], r["item"]): r for r in map(json.loads, labels_path(
        argparse.Namespace(**{**vars(args), "rubric": "v1", "dir": args.strata_dir})).read_text(encoding="utf-8").splitlines())}
    by: dict[tuple[int, bool], list[int]] = defaultdict(list)
    for path in args.human:
        for h in json.loads(Path(path).read_text(encoding="utf-8")):
            if (h["qid"], h["item"]) in v1:
                by[stratum(v1[(h["qid"], h["item"])])].append(h["grade"])
    return ({s: sum(g >= 1 for g in v) / len(v) for s, v in by.items()},
            {s: sum(g == 2 for g in v) / len(v) for s, v in by.items()})


async def compare_banks(args: argparse.Namespace) -> int:
    """같은 정답으로 운영 검색(기준값·보너스 그대로)을 데이터셋 여럿에 돌려 견준다 — 데이터셋을 늘린 효과.

    정답은 모든 데이터셋의 후보를 합쳐 채점한 것이어야 한다 (뒤 데이터셋으로 pool·label --new-only).
    """
    queries = [q for q in load_queries(args.dir / "queries.yaml") if args.half in ("all", query_half(q))]
    rows = {(r["qid"], r["item"]): r for r in map(json.loads, labels_path(args).read_text(encoding="utf-8").splitlines())}
    load_env()
    p1, p2 = human_rates(args) if args.human else ({}, {})
    results = []
    for spec in args.banks:
        name, bank, cache = spec.split("=", 1)[0], *map(Path, spec.split("=", 1)[1].split(","))
        items = [i for i in load_items(bank) if i.format == args.format]
        personas = sorted(load_personas(bank))
        dense = Dense(GeminiEmbedder(), cache)
        await dense.prepare(items, [q.text for q in queries])
        per_kind: dict[str, list[dict]] = defaultdict(list)
        for q in queries:
            scores = dense.scores(q.text)
            for p in personas:
                grade = lambda i: rows[(q.id, i)]["grade"] if (q.id, i) in rows else 0  # noqa: B023
                usable = sum(grade(i.id) == 2 for i in slice_items(items, p))
                got = [i for i, _ in rank_slice(scores, items, p, min_score=MIN_SCORE)]
                strata = [stratum(rows[(q.id, i)]) if (q.id, i) in rows else (0, True) for i in got]
                per_kind[q.kind].append({
                    "usable": usable, "six": usable >= 6, "n": len(got), "got2": sum(grade(i) == 2 for i in got),
                    "prec": sum(grade(i) >= 1 for i in got) / len(got) if got else None,
                    "hprec": sum(p1.get(s, 0) for s in strata) / len(got) if got and p1 else None,
                    "hgot2": sum(p2.get(s, 0) for s in strata) if p2 else None})
        results.append((name, len(items), per_kind))
    lines = [f"# 데이터셋끼리 견주기 ({args.format}, 질의 {len(queries)}개 — {args.half}, 운영 검색 기준값 {MIN_SCORE})", "",
             " · ".join(f"{name} {n}건" for name, n, _ in results), "",
             "- 범위 안 바로 쓸 자료: 방송 하나가 찾는 범위(공통 + 프리셋 하나)에서 2점인 이야깃거리 수의 중앙값",
             "- 6건 이상: 갈래 6개를 데이터셋만으로 채울 수 있는 질의·프리셋의 비율",
             "- 사람 추정: LLM 정답의 층마다 사람이 준 점수 비율로 옮긴 값 (human_rates)", ""]
    head = ("| 질의 갈래 | 범위 안 바로 쓸 자료 | 6건 이상 | 돌려준 수 | 그중 바로 쓸 자료 | 정확도 "
            "| 정확도 (사람 추정) | 바로 쓸 자료 (사람 추정) |")
    lines += [head, "|---" * 8 + "|"]
    for kind in [*KINDS, "전체"]:
        cells = []
        for key, f in (("usable", "{:.0f}"), ("six", "{:.0%}"), ("n", "{:.1f}"), ("got2", "{:.1f}"),
                       ("prec", "{:.2f}"), ("hprec", "{:.2f}"), ("hgot2", "{:.1f}")):
            vals = []
            for _, _, per_kind in results:
                flat = [m for k in KINDS for m in per_kind[k]] if kind == "전체" else per_kind[kind]
                xs = [m[key] for m in flat if m[key] is not None]
                v = (sorted(xs)[len(xs) // 2] if key == "usable" else sum(xs) / len(xs)) if xs else None
                vals.append("-" if v is None else f.format(v))
            cells.append(" → ".join(vals))
        lines.append(f"| {kind} | " + " | ".join(cells) + " |")
    text = "\n".join(lines) + "\n"
    args.work.mkdir(parents=True, exist_ok=True)
    (args.work / f"banks.{args.format}.{args.half}.md").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


# ---------------------------------------------------------------- 사람 채점 페이지

LABEL_PAGE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><title>이야깃거리 검색 채점</title>
<style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;color:#222;line-height:1.6}
.q{font-size:1.4rem;font-weight:700;margin:.2rem 0 1rem}.item{border:1px solid #ccc;border-radius:8px;padding:1rem}
.t{font-weight:700}.btns{display:flex;gap:.5rem;margin:1rem 0}.btns button{flex:1;padding:.8rem;font-size:1rem;border-radius:8px;border:1px solid #888;background:#fff;cursor:pointer}
.btns button.on{background:#222;color:#fff}.meta{color:#666;font-size:.9rem}details{margin:1rem 0;color:#444;white-space:pre-wrap}
nav{display:flex;gap:.5rem;align-items:center}nav button{padding:.4rem .8rem}
</style></head><body>
<h2>이야깃거리 검색 채점</h2>
<details><summary>채점 기준</summary><div id="rule"></div></details>
<div class="meta" id="pos"></div>
<div class="meta">오늘의 주제</div><div class="q" id="q"></div>
<div class="item"><div class="t" id="t"></div><ul id="p"></ul></div>
<div class="btns"><button data-g="0">0 — 상관없음</button><button data-g="1">1 — 이어지지만 비틀어야</button><button data-g="2">2 — 바로 쓸 수 있음</button></div>
<nav><button id="prev">← 이전</button><button id="next">다음 →</button><span class="meta">키보드 0·1·2, ←·→</span>
<span style="flex:1"></span><button id="save">채점 결과 내려받기</button></nav>
<script>
const PAIRS = __PAIRS__;
document.getElementById('rule').textContent = __SYSTEM__;
const KEY = 'talkbank-eval-' + PAIRS.length + '-' + PAIRS[0].qid + PAIRS[0].item;
const grades = JSON.parse(localStorage.getItem(KEY) || '{}');
let i = Math.min(PAIRS.findIndex(p => !((p.qid + p.item) in grades)), PAIRS.length - 1); if (i < 0) i = 0;
function show(){const p = PAIRS[i];
 document.getElementById('pos').textContent = (i+1) + ' / ' + PAIRS.length + ' · 채점함 ' + Object.keys(grades).length;
 document.getElementById('q').textContent = p.query; document.getElementById('t').textContent = p.title;
 const ul = document.getElementById('p'); ul.innerHTML = ''; p.points.forEach(x => {const li = document.createElement('li'); li.textContent = x; ul.appendChild(li);});
 document.querySelectorAll('.btns button').forEach(b => b.classList.toggle('on', grades[p.qid + p.item] === +b.dataset.g));}
function set(g){const p = PAIRS[i]; grades[p.qid + p.item] = g; localStorage.setItem(KEY, JSON.stringify(grades)); if (i < PAIRS.length - 1) i++; show();}
document.querySelectorAll('.btns button').forEach(b => b.onclick = () => set(+b.dataset.g));
document.getElementById('prev').onclick = () => {if (i > 0) i--; show();};
document.getElementById('next').onclick = () => {if (i < PAIRS.length - 1) i++; show();};
document.addEventListener('keydown', e => {if ('012'.includes(e.key)) set(+e.key); if (e.key === 'ArrowLeft') document.getElementById('prev').click(); if (e.key === 'ArrowRight') document.getElementById('next').click();});
document.getElementById('save').onclick = () => {
 const out = PAIRS.filter(p => (p.qid + p.item) in grades).map(p => ({qid: p.qid, item: p.item, grade: grades[p.qid + p.item]}));
 const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 1)], {type: 'application/json'}));
 a.download = 'human.json'; a.click();};
show();
</script></body></html>
"""


# ---------------------------------------------------------------- 명령줄

def cli() -> int:
    parser = argparse.ArgumentParser(prog="onair-retrieval", description="이야깃거리 검색(RAG) 평가셋 (#421)")
    parser.add_argument("--dir", type=Path, default=EVAL_DIR, help="질의·후보·정답이 있는 폴더")
    parser.add_argument("--bank", type=Path, default=BANK_DIR)
    parser.add_argument("--work", type=Path, default=WORK_DIR, help="판정 원본·표본 페이지·점수표를 쓰는 곳")
    parser.add_argument("--format", default="talk", choices=["talk", "music"])
    parser.add_argument("--cache", type=Path, default=Path("var/talk_bank.sqlite"), help="768차원 벡터 캐시 (운영과 같은 것)")
    parser.add_argument("--dims", type=int, nargs="*", default=[768, 3072], help="견줄 임베딩 차원")
    parser.add_argument("--rubric", default="v1", choices=["v1", "v2"], help="채점 기준 (정답 파일도 기준마다 따로)")
    parser.add_argument("--model", default="gemini-4-carbon", help="채점 모델")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pool")
    p.add_argument("--depth", type=int, default=POOL_DEPTH)
    lab = sub.add_parser("label")
    lab.add_argument("--votes", type=int, default=3)
    lab.add_argument("--parallel", type=int, default=16)
    lab.add_argument("--temperature", type=float, default=0.7)
    lab.add_argument("--limit", type=int, default=0, help="앞 질의 몇 개만 (비용을 먼저 보려고)")
    lab.add_argument("--only", nargs="*", default=[], help="이 human.json들에 있는 쌍만 채점한다")
    lab.add_argument("--new-only", action="store_true", help="정답이 아직 없는 쌍만 채점한다 (데이터셋을 늘린 뒤)")
    lab.add_argument("--price-in", type=float, default=2.0, help="입력 100만 토큰당 달러")
    lab.add_argument("--price-out", type=float, default=10.0)
    s = sub.add_parser("sample")
    s.add_argument("--n", type=int, default=150)
    s.add_argument("--seed", type=int, default=421)
    s.add_argument("--unanimous", choices=["any", "yes", "no"], default="any", help="판정이 모두 같았던 쌍만(yes)·갈린 쌍만(no)")
    s.add_argument("--exclude", nargs="*", default=[], help="이미 채점한 human.json들")
    s.add_argument("--out", default="label.html")
    a = sub.add_parser("agree")
    a.add_argument("human", nargs="+", help="사람 채점 파일들 (같은 쌍이면 뒤의 것)")
    a.add_argument("--half", choices=["all", "dev", "test"], default="all")
    a.add_argument("--strata-from", default="v1", help="층을 정하는 정답 (표본을 뽑은 기준) — 가중은 언제나 이 층으로")
    sc = sub.add_parser("score")
    sc.add_argument("--half", choices=["all", "dev", "test"], default="all", help="질의 절반만 (query_half)")
    cb = sub.add_parser("compare-banks", help="같은 정답으로 데이터셋 여럿을 견준다")
    cb.add_argument("banks", nargs="+", metavar="이름=데이터셋폴더,벡터캐시")
    cb.add_argument("--half", choices=["all", "dev", "test"], default="all")
    cb.add_argument("--human", nargs="*", default=[], help="사람 채점 파일 — 주면 사람 기준 추정을 함께 낸다")
    cb.add_argument("--strata-dir", type=Path, default=EVAL_DIR, help="사람 채점 표본을 뽑은 v1 정답이 있는 폴더")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    match args.cmd:
        case "pool":
            return asyncio.run(pool(args))
        case "label":
            return asyncio.run(label(args))
        case "sample":
            return sample(args)
        case "agree":
            return agree(args)
        case "score":
            return asyncio.run(score(args))
        case "compare-banks":
            return asyncio.run(compare_banks(args))
    return 2


if __name__ == "__main__":
    raise SystemExit(cli())
