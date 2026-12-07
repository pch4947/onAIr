// 자막 글자 색·배경 (#435) — 방송 화면의 자막과 설정 화면의 미리보기가 같은 클래스를 쓴다
import type { CaptionBackground, CaptionColor } from '@/shared/settings'

const TEXT: Record<CaptionColor, string> = {
  white: 'text-white', yellow: 'text-yellow-300', sky: 'text-sky-300', black: 'text-black',
}

const BOX: Record<CaptionBackground, string> = {
  none: '', dim: 'rounded-md bg-black/60', black: 'rounded-md bg-black', white: 'rounded-md bg-white',
}

// pad: 배경이 있을 때만 붙이는 안쪽 여백 — 글자 크기마다 다르다
export function captionStyle(color: CaptionColor, background: CaptionBackground, pad: string): string {
  return background === 'none' ? TEXT[color] : `${TEXT[color]} ${BOX[background]} ${pad}`
}
