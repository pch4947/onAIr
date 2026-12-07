import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { checkPersonaDraft, getVoices } from '@/routes/station-create/api'
import { VoiceSelect } from '@/routes/station-create/VoiceSelect'
import type { Persona } from '@/shared/types'

const fieldLabelClass = 'text-[13px] font-medium text-label'
const textInputClass =
  'h-10 w-full rounded-lg border border-field-border bg-field-bg px-3.5 text-base text-text placeholder:text-field-placeholder md:text-[13px]'
const errorTextClass = 'block text-xs text-danger'

interface ListFieldProps {
  label: string
  items: string[]
  onChange: (items: string[]) => void
  maxItemLength: number
  minItems?: number
  maxItems: number
  errorFor: (index: number) => string | undefined
}

function ListField({ label, items, onChange, maxItemLength, minItems = 0, maxItems, errorFor }: ListFieldProps) {
  return (
    <div className="flex flex-col gap-2">
      <span className={fieldLabelClass}>
        {label} ({items.length}/{maxItems})
      </span>
      {items.map((item, index) => (
        <div key={index} className="flex flex-col gap-1">
          <div className="flex gap-2">
            <input
              type="text"
              value={item}
              maxLength={maxItemLength}
              onChange={(event) => {
                const next = [...items]
                next[index] = event.target.value
                onChange(next)
              }}
              className={textInputClass}
            />
            {items.length > minItems && (
              <button
                type="button"
                onClick={() => onChange(items.filter((_, i) => i !== index))}
                className="shrink-0 rounded-md border border-field-border px-3 text-xs text-text-muted"
              >
                삭제
              </button>
            )}
          </div>
          <span className={errorTextClass}>{errorFor(index) || ' '}</span>
        </div>
      ))}
      {items.length < maxItems && (
        <button
          type="button"
          onClick={() => onChange([...items, ''])}
          className="self-start rounded-md border border-dashed border-field-border px-3.5 py-1.5 text-xs text-text-muted"
        >
          + 추가
        </button>
      )}
    </div>
  )
}

interface PersonaEditStepProps {
  persona: Persona
  isSubmitting: boolean
  submitError: string
  onBack: () => void
  onConfirm: (persona: Persona) => void
  // 마이페이지 "내 DJ" 수정(#437)도 이 화면을 쓴다 — 문구와 목소리 칸만 다르다
  title?: string
  subtitle?: string
  backLabel?: string
  submitLabel?: string
  submittingLabel?: string
  showVoice?: boolean
}

export function PersonaEditStep({
  persona, isSubmitting, submitError, onBack, onConfirm,
  title = '캐릭터를 다듬어주세요', subtitle = '방송 중에는 바뀌지 않으니 지금 확인해주세요', backLabel = '다시 고르기',
  submitLabel = '방 만들기', submittingLabel = '방 만드는 중...', showVoice = false,
}: PersonaEditStepProps) {
  const voices = useQuery({ queryKey: ['voices'], queryFn: getVoices, enabled: showVoice, staleTime: 60_000 })
  const [voice, setVoice] = useState(persona.voice)
  const [djName, setDjName] = useState(persona.djName)
  const [concept, setConcept] = useState(persona.concept)
  const [tone, setTone] = useState(persona.tone)
  const [examples, setExamples] = useState(persona.examples)
  const [signaturePhrases, setSignaturePhrases] = useState(persona.signaturePhrases)
  const [forbidden, setForbidden] = useState(persona.forbidden)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [isChecking, setIsChecking] = useState(false)
  const [checkError, setCheckError] = useState('')

  // 검사하는 동안 창을 닫으면 이 단계가 사라진다 — 그 뒤에 검사가 끝나도 방송을 만들지 않는다 (#366)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault()
    // 앞뒤 공백을 지우고 빈 칸은 뺀다 — 서버는 빈 값을 영어 오류(String should have at least 1 character)로 거절한다
    const clean = (items: string[]) => items.map((item) => item.trim()).filter(Boolean)
    const next: Persona = {
      ...persona, voice, djName: djName.trim(), concept: concept.trim(), tone: tone.trim(),
      examples: clean(examples), signaturePhrases: clean(signaturePhrases), forbidden: clean(forbidden),
    }
    const blanks: Record<string, string> = {}
    if (!next.djName) blanks['persona.dj_name'] = 'DJ 이름을 입력해주세요'
    if (showVoice && voices.data && !voices.data.some((item) => item.id === voice)) {
      blanks['persona.voice'] = '목소리를 골라주세요'
    }
    if (!next.concept) blanks['persona.concept'] = '컨셉을 입력해주세요'
    if (!next.tone) blanks['persona.tone'] = '말투 묘사를 입력해주세요'
    if (next.examples.length < 3) blanks['persona.examples'] = '예시 멘트를 3개 이상 채워주세요'
    if (Object.keys(blanks).length > 0) {
      setFieldErrors(blanks)
      return
    }
    setIsChecking(true)
    setCheckError('')
    try {
      const result = await checkPersonaDraft(next)
      if (!mounted.current) return
      if (!result.ok) {
        const nextErrors: Record<string, string> = {}
        for (const error of result.errors) nextErrors[error.field] = error.reason
        setFieldErrors(nextErrors)
        setCheckError(result.errors.map((error) => error.reason).join(' / ') || '입력 내용을 확인해주세요.')
        return
      }
      setFieldErrors({})
      onConfirm(next)
    } catch (error) {
      setCheckError(error instanceof Error ? error.message : '검증 요청을 완료하지 못했어요.')
    } finally {
      setIsChecking(false)
    }
  }

  return (
    <form onSubmit={handleSubmit}>
      <fieldset disabled={isChecking || isSubmitting} className="flex w-full flex-col gap-5">
      <div className="flex flex-col gap-1">
        <h1 className="text-[22px] font-semibold text-text">{title}</h1>
        <p className="text-[13px] text-text-muted">{subtitle}</p>
      </div>

      <label className="flex flex-col gap-1.5">
        <span className={fieldLabelClass}>DJ 이름</span>
        <input
          type="text"
          value={djName}
          maxLength={20}
          onChange={(event) => setDjName(event.target.value)}
          className={textInputClass}
        />
        <span className={errorTextClass}>{fieldErrors['persona.dj_name'] || ' '}</span>
      </label>

      {showVoice && (
        <label className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>목소리</span>
          <VoiceSelect voices={voices.data ?? []} value={voice} onChange={setVoice} />
          <span className={errorTextClass}>
            {fieldErrors['persona.voice'] || (voices.isError ? '목소리 목록을 불러오지 못했어요' : ' ')}
          </span>
        </label>
      )}

      <label className="flex flex-col gap-1.5">
        <span className={fieldLabelClass}>컨셉</span>
        <input
          type="text"
          value={concept}
          maxLength={60}
          onChange={(event) => setConcept(event.target.value)}
          className={textInputClass}
        />
        <span className={errorTextClass}>{fieldErrors['persona.concept'] || ' '}</span>
      </label>

      <label className="flex flex-col gap-1.5">
        <span className={fieldLabelClass}>말투 묘사</span>
        <input
          type="text"
          value={tone}
          maxLength={100}
          onChange={(event) => setTone(event.target.value)}
          className={textInputClass}
        />
        <span className={errorTextClass}>{fieldErrors['persona.tone'] || ' '}</span>
      </label>

      <ListField
        label="예시 멘트"
        items={examples}
        onChange={setExamples}
        maxItemLength={150}
        minItems={3}
        maxItems={5}
        errorFor={(index) => fieldErrors[`persona.examples.${index}`] || fieldErrors['persona.examples']}
      />

      <ListField
        label="입버릇"
        items={signaturePhrases}
        onChange={setSignaturePhrases}
        maxItemLength={30}
        maxItems={3}
        errorFor={(index) => fieldErrors[`persona.signature_phrases.${index}`] || fieldErrors['persona.signature_phrases']}
      />

      <ListField
        label="금지 사항"
        items={forbidden}
        onChange={setForbidden}
        maxItemLength={50}
        maxItems={10}
        errorFor={(index) => fieldErrors[`persona.forbidden.${index}`] || fieldErrors['persona.forbidden']}
      />

      {submitError && <p className="text-xs text-danger">{submitError}</p>}
      {checkError && <p role="alert" className="text-xs text-danger">{checkError}</p>}

      <div className="flex gap-2">
        <button
          type="button"
          onClick={onBack}
          className="rounded-md border border-field-border px-4 py-2.5 text-[13px] font-medium text-text-muted"
        >
          {backLabel}
        </button>
        <button
          type="submit"
          disabled={isChecking || isSubmitting}
          className="rounded-md bg-primary px-5 py-2.5 text-[13px] font-semibold text-white disabled:opacity-60"
        >
          {isChecking ? '확인 중...' : isSubmitting ? submittingLabel : submitLabel}
        </button>
      </div>
      </fieldset>
    </form>
  )
}
