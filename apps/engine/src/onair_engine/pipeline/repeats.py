"""방송에서 이미 여러 번 쓴 표현 — 같은 구절이 멘트마다 되풀이되지 않게 한다.

직전 멘트 맥락(pipeline._recent)은 최근 몇 개만 본다. 주제를 풀어 말한 구절처럼 코너에 들어올 때마다
한 번씩 나오는 말은 그 창 밖에 있어 걸리지 않는다 — 2026-11-15 실제 방송에서 주제가 "수능 D-4 화이팅"일 때
"수능이 나흘 남은 오늘"이 방송 내내 되풀이됐다. 그래서 방송 전체에서 어절 묶음을 세어, 여러 멘트에 나온
묶음을 다음 프롬프트에 알려 준다.

LLM을 쓰지 않는다. 형태소 분석 없이 어절 3~4개 묶음을 그대로 센다 — 조사만 바꿔 되풀이한 말은 못 잡는다.
"""
from __future__ import annotations

from collections import Counter
from itertools import pairwise

_SIZES = (4, 3, 2)  # 어절 수
# 두 어절은 "것 같아요"처럼 말버릇이 아닌 문법 표현이 걸린다 — 길고 세 번 넘게 나온 것만 센다.
# 2026-11-15 실제 LLM 실행에서 "수능까지 나흘"이 말을 바꿔 가며 방송당 4~11번 나왔다 (T-012)
_PAIR_MIN_SCRIPTS = 3
_PAIR_MIN_CHARS = 6  # 띄어쓰기를 뺀 글자 수
_EDGE = " \t\n.,!?…~\"'“”‘’()[]·"
MIN_SCRIPTS = 2  # 서로 다른 멘트 이만큼에 나왔으면 이미 여러 번 쓴 표현이다
# 분위기를 내는 낱말 — 어절 묶음으로는 잡히지 않아 낱말로 따로 센다. 차분한 DJ의 멘트 151개에 "마음"이 62번,
# "곁에" 15번, "조용히" 11번 나왔고, 들은 사람이 "조용히, 놓아둘게요, 머무름, 천천히가 너무 반복된다"고 짚었다
# (실행 20261123-132356). 어간으로 적는다 — "놓아둘게요", "놓아 드려요"가 모두 "놓아"에 걸린다
MOOD_WORDS = ("조용히", "천천히", "마음", "곁에", "잠시", "잠깐", "놓아", "머무", "온기", "포근", "살며시", "가만히", "여운")
MOOD_WORD_MIN_SCRIPTS = 3  # 서로 다른 멘트 이만큼에 나왔으면 그만 쓰게 한다 [임시값]
MAX_PHRASES = 6  # 프롬프트에 알려 주는 수 — 많으면 지시가 묻힌다


def _words(text: str) -> list[str]:
    return [w for w in (token.strip(_EDGE) for token in text.split()) if w]


def _pairs(words: list[str]) -> set[tuple[str, str]]:
    return set(pairwise(words))


def _phrases(words: list[str]) -> set[str]:
    return {" ".join(words[i:i + n]) for n in _SIZES for i in range(len(words) - n + 1)}


def _compact(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum())


def has_phrase(text: str, phrases: list[str] | tuple[str, ...]) -> bool:
    """대본에 입버릇이 들었는지 — 띄어쓰기와 문장부호는 보지 않는다("가자 가자!" = "가자, 가자")."""
    compact = _compact(text)
    return any(_compact(p) and _compact(p) in compact for p in phrases)


def _without(words: list[str], own: list[str] | tuple[str, ...]) -> list[list[str]]:
    """대본 어절에서 입버릇을 걷어 낸 조각들 — 조각을 넘는 묶음은 만들지 않는다."""
    spans = [ws for ws in (_words(p) for p in own) if ws]
    pieces: list[list[str]] = [[]]
    i = 0
    while i < len(words):
        hit = next((ws for ws in spans if words[i:i + len(ws)] == ws), None)
        if hit:
            pieces.append([])
            i += len(hit)
        else:
            pieces[-1].append(words[i])
            i += 1
    return [p for p in pieces if p]


class WornPhrases:
    def __init__(self, min_scripts: int = MIN_SCRIPTS, max_phrases: int = MAX_PHRASES):
        self.min_scripts = min_scripts
        self.max_phrases = max_phrases
        self._counts: Counter[str] = Counter()
        self._last_seen: dict[str, int] = {}
        self._words: Counter[str] = Counter()  # 분위기를 내는 낱말이 나온 멘트 수
        self._scripts = 0

    def clear(self) -> None:
        self._counts.clear()
        self._last_seen.clear()
        self._words.clear()
        self._scripts = 0

    def add(self, script: str, material: str = "", own: list[str] | tuple[str, ...] = ()) -> None:
        """대본 하나를 센다. 소재(프롬프트의 곡 제목·청취자 글·주제)에 있는 말이 든 묶음은 세지 않는다 —
        DJ의 말버릇이 아니라 말해야 하는 내용이다. 소재와 이어진 두 어절이 겹치면 소재의 말로 본다.

        own은 페르소나의 입버릇이다 — 되풀이해 들려야 하는 말이라 세지 않는다. 세던 때는 세 어절 입버릇이 두 멘트에
        나오면 "이미 여러 번 쓴 표현"으로 알려져 더 나오지 않았고, 새벽의 "천천히 가요"는 분위기 낱말 "천천히"에 걸렸다 (#454)
        """
        self._scripts += 1
        pieces = _without(_words(script), own)
        rest = " ".join(" ".join(piece) for piece in pieces)
        self._words.update(word for word in MOOD_WORDS if word in rest and word not in material)
        given = _pairs(_words(material))
        for phrase in set().union(*(_phrases(piece) for piece in pieces)):
            if not _pairs(phrase.split()) & given:
                self._counts[phrase] += 1
                self._last_seen[phrase] = self._scripts

    def worn_words(self) -> list[str]:
        """여러 멘트에 나온 분위기 낱말 — 많이 쓴 것부터."""
        return [word for word, n in self._words.most_common() if n >= MOOD_WORD_MIN_SCRIPTS]

    def _needed(self, phrase: str) -> float:
        """이만큼의 멘트에 나와야 되풀이로 본다. 짧은 두 어절은 세지 않는다."""
        if phrase.count(" ") > 1:
            return self.min_scripts
        if len(phrase.replace(" ", "")) < _PAIR_MIN_CHARS:
            return float("inf")
        return max(self.min_scripts, _PAIR_MIN_SCRIPTS)

    def worn(self) -> list[str]:
        """여러 멘트에 나온 표현 — 많이 쓴 것, 최근에 쓴 것, 긴 것 순. 이미 고른 표현과 겹치는 묶음은 뺀다."""
        found = [p for p, n in self._counts.items() if n >= self._needed(p)]
        found.sort(key=lambda p: (-self._counts[p], -self._last_seen[p], -len(p), p))
        picked: list[str] = []
        seen: set[tuple[str, str]] = set()
        for phrase in found:
            pairs = _pairs(phrase.split())
            if pairs & seen:  # 같은 구절에서 나온 묶음이다 — 하나만 알린다
                continue
            picked.append(phrase)
            seen |= pairs
            if len(picked) == self.max_phrases:
                break
        return picked
