import { curatedVoiceLabel, voiceChoiceGroups } from '@/routes/station-create/voiceOptions'
import type { Voice } from '@/shared/types'

const selectInputClass =
  'h-10 w-full appearance-none rounded-lg border border-field-border bg-field-bg pl-3.5 pr-9 text-[13px] text-text'

// 목소리 드롭다운. 추천 목록 밖이지만 엔진에는 있는 목소리(저장한 DJ의 예전 목소리 등)는 "지금 목소리"로 맨 위에 둔다.
// 엔진에도 없는 목소리면 빈 선택으로 보여 다른 목소리를 고르게 한다 (#437)
export function VoiceSelect({ voices, value, onChange, label }: {
  voices: Voice[]
  value: string
  onChange: (id: string) => void
  label?: string
}) {
  const groups = voiceChoiceGroups(voices)
  const listed = groups.some((group) => group.choices.some((choice) => choice.id === value))
  const current = listed ? undefined : voices.find((voice) => voice.id === value)
  return (
    <div className="relative">
      <select
        value={voices.length > 0 && !listed && !current ? '' : value}
        onChange={(event) => onChange(event.target.value)}
        aria-label={label}
        className={selectInputClass}
      >
        {voices.length === 0 && <option value="">불러오는 중...</option>}
        {voices.length > 0 && !listed && !current && <option value="" disabled>목소리를 골라주세요</option>}
        {current && <option value={current.id}>{curatedVoiceLabel(current.id) ?? current.name} (지금 목소리)</option>}
        {groups.map((group) => {
          const options = group.choices.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)
          return group.label ? <optgroup key={group.label} label={group.label}>{options}</optgroup> : options
        })}
      </select>
      <span className="pointer-events-none absolute right-3.5 top-1/2 -translate-y-1/2 text-base text-text-muted">
        ▾
      </span>
    </div>
  )
}
