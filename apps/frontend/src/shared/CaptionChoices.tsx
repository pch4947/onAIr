// 자막 글자 색·배경 고르기 (#435) — 설정 화면과 청취 화면의 자막 메뉴가 같이 쓴다
import {
  CAPTION_BACKGROUNDS, CAPTION_COLORS, type CaptionBackground, type CaptionColor,
} from '@/shared/settings'

// light: 밝은 설정 화면, dark: 어두운 방송 화면 위의 메뉴
type Tone = 'light' | 'dark'

const COLOR_LABEL: Record<CaptionColor, string> = { white: '흰색', yellow: '노랑', sky: '하늘', black: '검정' }
const BACKGROUND_LABEL: Record<CaptionBackground, string> = { none: '없음', dim: '반투명', black: '검정', white: '흰색' }
const COLOR_SWATCH: Record<CaptionColor, string> = {
  white: 'bg-white', yellow: 'bg-yellow-300', sky: 'bg-sky-300', black: 'bg-black',
}
const BACKGROUND_SWATCH: Record<CaptionBackground, string> = {
  none: 'border-dashed bg-transparent', dim: 'bg-black/60', black: 'bg-black', white: 'bg-white',
}

function SwatchChoice<T extends string>({ label, options, value, labels, swatches, tone, onChange }: {
  label: string; options: T[]; value: T; labels: Record<T, string>; swatches: Record<T, string>; tone: Tone
  onChange: (next: T) => void
}) {
  const dark = tone === 'dark'
  return (
    <div role="radiogroup" aria-label={label} className={`flex w-fit rounded-md border p-0.5 ${dark ? 'border-white/15' : 'border-border'}`}>
      {options.map((option) => (
        <button
          key={option}
          type="button"
          role="radio"
          aria-checked={value === option}
          onClick={() => onChange(option)}
          className={`flex items-center gap-1.5 rounded px-2.5 py-1 text-xs font-semibold ${
            value === option ? 'bg-primary text-white' : dark ? 'text-white/70' : 'text-text-muted'
          }`}
        >
          <span aria-hidden className={`size-3 rounded-full border ${dark ? 'border-white/40' : 'border-field-border'} ${swatches[option]}`} />
          {labels[option]}
        </button>
      ))}
    </div>
  )
}

export function CaptionColorChoice({ value, onChange, tone = 'light' }: {
  value: CaptionColor; onChange: (next: CaptionColor) => void; tone?: Tone
}) {
  return (
    <SwatchChoice label="자막 글자 색" options={CAPTION_COLORS} value={value} labels={COLOR_LABEL}
      swatches={COLOR_SWATCH} tone={tone} onChange={onChange} />
  )
}

export function CaptionBackgroundChoice({ value, onChange, tone = 'light' }: {
  value: CaptionBackground; onChange: (next: CaptionBackground) => void; tone?: Tone
}) {
  return (
    <SwatchChoice label="자막 배경" options={CAPTION_BACKGROUNDS} value={value} labels={BACKGROUND_LABEL}
      swatches={BACKGROUND_SWATCH} tone={tone} onChange={onChange} />
  )
}
