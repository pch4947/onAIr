// 청취 화면 자막 (#435) — 멘트 대본을 짧은 줄로 나누고, 지금 들리는 위치에 맞는 줄을 고른다.
// TTS가 글자별 시각을 주지 않아 멘트 길이를 줄의 글자 수 비율로 나눠 추정한다 (문장 사이 쉼 때문에 1초 안팎 어긋날 수 있다)
import type { Caption } from '@/shared/types'

// 한 줄에 싣는 최대 글자 수. 넘는 문장은 쉼표에서, 그래도 길면 띄어쓰기에서 나눈다 — 한 줄이 길면
// 모바일에서 말줄임으로 잘리거나 재생 컨트롤에 가린다. 40자는 데스크톱 2줄, 모바일 채팅 숨김 3줄 안에 든다
export const MAX_LINE_CHARS = 40

// 문장 끝(. ? ! …, 뒤따르는 따옴표·괄호 포함) 다음의 공백에서 나눈다. 공백이 없는 "3.5"는 나누지 않는다
const SENTENCE_END = /([.?!…]+["'”’)\]]*)\s+/

export function splitSentences(text: string): string[] {
  const parts = text.replace(/\s+/g, ' ').trim().split(SENTENCE_END)
  const sentences: string[] = []
  for (let index = 0; index < parts.length; index += 2) {
    const sentence = (parts[index] + (parts[index + 1] ?? '')).trim()
    if (sentence) sentences.push(sentence)
  }
  return sentences
}

function splitLong(sentence: string): string[] {
  if (sentence.length <= MAX_LINE_CHARS) return [sentence]
  const pieces = sentence.split(', ').map((piece, index, all) => (index < all.length - 1 ? `${piece},` : piece))
  const lines: string[] = []
  let line = ''
  for (const piece of pieces) {
    if (line && line.length + 1 + piece.length > MAX_LINE_CHARS) {
      lines.push(line)
      line = piece
    } else {
      line = line ? `${line} ${piece}` : piece
    }
  }
  if (line) lines.push(line)
  return lines.flatMap(splitAtSpaces)
}

// 쉼표 없이 긴 조각은 띄어쓰기에서 비슷한 길이로 나눈다. 41자를 "40자 + 낱말 하나"로 남기지 않게
// 줄 수를 먼저 정하고, 그 평균 길이에 더 가까운 띄어쓰기에서 끊는다. 띄어쓰기 없이 40자를 넘는 낱말은 그대로 둔다
function splitAtSpaces(text: string): string[] {
  if (text.length <= MAX_LINE_CHARS) return [text]
  const target = text.length / Math.ceil(text.length / MAX_LINE_CHARS)
  const lines: string[] = []
  let line = ''
  for (const word of text.split(' ')) {
    const next = line ? `${line} ${word}` : word
    if (line && (next.length > MAX_LINE_CHARS || next.length - target > target - line.length)) {
      lines.push(line)
      line = word
    } else {
      line = next
    }
  }
  if (line) lines.push(line)
  return lines
}

export function captionLines(text: string): string[] {
  return splitSentences(text).flatMap(splitLong)
}

export interface CaptionLine {
  key: string // 멘트 ID와 줄 번호 — 줄이 바뀔 때만 화면을 다시 그린다
  text: string
}

// playingMs: 지금 들리는 위치의 방송 시각(ms, PROGRAM-DATE-TIME 기준). 멘트가 아닌 때(곡·무음)는 null
export function captionAt(captions: Caption[], playingMs: number): CaptionLine | null {
  let current: Caption | null = null
  for (const caption of captions) {
    const start = caption.startedAt * 1000
    if (start <= playingMs && playingMs < start + caption.durationMs
      && (!current || caption.startedAt > current.startedAt)) {
      current = caption
    }
  }
  if (!current) return null
  const lines = captionLines(current.text)
  if (!lines.length) return null
  const weights = lines.map((line) => line.replace(/\s/g, '').length || 1)
  const total = weights.reduce((sum, weight) => sum + weight, 0)
  let position = ((playingMs - current.startedAt * 1000) / current.durationMs) * total
  for (let index = 0; index < lines.length; index += 1) {
    if (position < weights[index]) return { key: `${current.segmentId}:${index}`, text: lines[index] }
    position -= weights[index]
  }
  return { key: `${current.segmentId}:${lines.length - 1}`, text: lines[lines.length - 1] }
}
