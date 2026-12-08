"""이야깃거리 검색 평가셋 (#421) — 평가 도구가 운영 검색과 같은 순위를 매기는가, 점수 계산이 맞는가."""
import asyncio
from pathlib import Path

import pytest

from onair_engine.eval.retrieval import (
    Bm25,
    load_queries,
    metrics,
    parse_grades,
    rank_slice,
    rrf,
    tokens,
    weighted_kappa,
)
from onair_engine.inputs.talk_bank import BankItem, TalkBank
from onair_engine.pipeline.embed import DummyEmbedder, dot


def _item(i, theme, title, persona, points=("하나", "둘")):
    return BankItem(id=f"talk.{persona}.{i}", theme=theme, title=title, points=tuple(points), format="talk", persona=persona)


ITEMS = [
    _item(1, "겨울 간식", "붕어빵 봉투를 품에 안고 걷는 길", "common"),
    _item(2, "겨울 간식", "호떡 꿀에 입천장을 데는 순간", "a"),
    _item(3, "겨울 간식", "군고구마 트럭을 따라가는 저녁", "b"),
    _item(4, "시험 기간", "도서관 열람실 자리 맡기", "a"),
    _item(5, "시험 기간", "벼락치기 밤샘 뒤의 아침", "common"),
    _item(6, "라면", "라면 물 맞추기 논쟁", "b"),
]
PERSONAS = {"a": "조용한 새벽 DJ. 차분하게 말한다", "b": "밝은 아침 DJ. 힘차게 말한다"}


@pytest.mark.parametrize("persona", ["a", "b"])
def test_rank_slice_matches_talk_bank_search(persona):
    """평가 도구가 재는 것이 운영 검색이어야 한다 — 같은 벡터면 같은 것을 같은 순서로 돌려준다."""
    emb = DummyEmbedder()
    bank = TalkBank(ITEMS, PERSONAS, emb, min_score=0.05)
    topic = "겨울에 먹는 간식"
    found = asyncio.run(bank.search(topic, fmt="talk", persona=PERSONAS[persona], k=3))
    assert found.persona == persona

    async def scores():
        (q,) = await emb.embed([topic], query=True)
        vecs = await emb.embed([i.text() for i in ITEMS])
        return {i.id: dot(q, v) for i, v in zip(ITEMS, vecs, strict=True)}

    mine = rank_slice(asyncio.run(scores()), ITEMS, persona, min_score=0.05, k=3)
    assert [i for i, _ in mine] == [h.item.id for h in found.hits]
    assert [round(s, 6) for _, s in mine] == [round(h.score, 6) for h in found.hits]


def test_rank_slice_bonus_and_threshold():
    scores = {"talk.common.1": 0.70, "talk.a.2": 0.695, "talk.b.3": 0.9, "talk.common.5": 0.60}
    got = rank_slice(scores, ITEMS, "a", bonus=0.01, min_score=0.66)
    assert [i for i, _ in got] == ["talk.a.2", "talk.common.1"]  # 다른 프리셋(b) 것은 범위 밖, 0.60은 버림
    assert rank_slice(scores, ITEMS, "a", bonus=0.0, min_score=None)[0][0] == "talk.common.1"


def test_tokens_overlap_despite_particles():
    assert set(tokens("붕어빵을")) & set(tokens("붕어빵"))
    assert tokens("MBTI") == ["mb", "bt", "ti"]


def test_bm25_prefers_word_overlap():
    s = Bm25(ITEMS).scores("라면 끓이기")
    assert max(s, key=s.get) == "talk.b.6"


def test_rrf_rewards_agreement():
    fused = rrf(["x", "y", "z"], ["y", "x", "w"])
    assert fused["x"] == fused["y"] > fused["z"] == fused["w"]


def test_parse_grades():
    assert parse_grades('생각...\n{"grades": {"1": 2, "2": 0}}', 2) == {1: 2, 2: 0}
    with pytest.raises(ValueError):
        parse_grades('{"grades": {"1": 2}}', 2)
    with pytest.raises(ValueError):
        parse_grades('{"grades": {"1": 5, "2": 0}}', 2)


def test_metrics():
    grades = {"a": 2, "b": 1, "c": 2, "d": 0}
    m = metrics(["d", "a", "b"], grades, ["a", "b", "c", "d"], k=3)
    assert m["recall"] == 0.5  # 2점 둘 중 하나
    assert m["precision"] == pytest.approx(2 / 3)
    assert m["junk"] == 1
    assert 0 < m["ndcg"] < 1
    assert metrics(["a", "c", "b"], grades, list(grades), k=3)["ndcg"] == pytest.approx(1.0)
    empty = metrics([], {"x": 0}, ["x"])
    assert empty["recall"] is None and empty["any"] == 0 and empty["n"] == 0


def test_weighted_kappa():
    assert weighted_kappa([0, 1, 2, 2], [0, 1, 2, 2]) == pytest.approx(1.0)
    assert weighted_kappa([0, 0, 2, 2], [2, 2, 0, 0]) < 0
    near = weighted_kappa([0, 1, 2, 2, 0], [0, 2, 2, 2, 0])
    far = weighted_kappa([0, 1, 2, 2, 0], [2, 1, 2, 2, 0])
    assert near > far  # 0↔2로 갈린 것이 1↔2로 갈린 것보다 무겁다


def test_queries_file_loads():
    queries = load_queries(Path(__file__).parents[1] / "config/talk_bank_eval/queries.yaml")
    assert len(queries) >= 150
    assert {q.kind for q in queries} == {"exact", "paraphrase", "partial", "absent"}
    assert all(q.theme for q in queries if q.kind == "paraphrase")


def test_weighted_kappa_weights_equal_repeating_rows():
    a, b = [0, 1, 2, 2, 0], [0, 2, 2, 1, 0]
    assert weighted_kappa(a, b, weights=[1, 3, 1, 1, 2]) == pytest.approx(
        weighted_kappa([0, 1, 1, 1, 2, 2, 0, 0], [0, 2, 2, 2, 2, 1, 0, 0]))


def test_query_half_is_stable_and_splits_every_kind():
    from onair_engine.eval.retrieval import query_half
    queries = load_queries(Path(__file__).parents[1] / "config/talk_bank_eval/queries.yaml")
    halves = {q.id: query_half(q) for q in queries}
    assert halves == {q.id: query_half(q) for q in queries}  # 실행마다 같다
    for kind in ("exact", "paraphrase", "partial", "absent"):
        got = {halves[q.id] for q in queries if q.kind == kind}
        assert got == {"dev", "test"}
