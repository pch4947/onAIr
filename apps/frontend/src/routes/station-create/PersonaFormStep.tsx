import { useEffect, useState } from 'react'
import { GENRE_OPTIONS, MAX_MUSIC_TASTE, getVoices } from '@/routes/station-create/api'
import { DjSummary } from '@/routes/station-create/DjSummary'
import { FirstSongField } from '@/routes/station-create/FirstSongField'
import { EMPTY_FIRST_SONG, firstSongError, firstSongUrl } from '@/routes/station-create/firstSong'
import type { FirstSongValue } from '@/routes/station-create/firstSong'
import { defaultVoiceId } from '@/routes/station-create/voiceOptions'
import { VoiceSelect } from '@/routes/station-create/VoiceSelect'
import { ENERGY_OPTIONS, FORMALITY_OPTIONS, HUMOR_OPTIONS } from '@/shared/personaLabels'
import type {
  Energy,
  Formality,
  Humor,
  Intensity,
  NewsSection,
  PersonaForm,
  SavedPersona,
  StationFormat,
  StationInfo,
  TalkCorner,
  Voice,
} from '@/shared/types'

const BROADCAST_MINUTES_OPTIONS = [30, 45, 60]

// 'DJ 대 청취자' 코너는 폐지했다 (#404, 2026-12-01) — 고를 수 없게만 했다. 되살리려면 다시 넣는다:
// { value: 'dj_vs_listeners', label: 'DJ와의 미니게임' }
const CORNER_OPTIONS: { value: TalkCorner; label: string }[] = [
  { value: 'story_corner', label: '게시판 사연 읽기' },
  { value: 'text_corner', label: '채팅 소통' },
  { value: 'topic_talk', label: '주제 토크' },
]
const NEWS_SECTION_OPTIONS: { value: NewsSection; label: string }[] = [
  { value: 'general', label: '종합' },
  { value: 'economy', label: '경제' },
  { value: 'it', label: 'IT' },
  { value: 'sports', label: '스포츠' },
  { value: 'culture', label: '문화' },
]
const INTENSITY_OPTIONS: { value: Intensity; label: string }[] = [
  { value: 'low', label: '낮음' },
  { value: 'mid', label: '보통' },
  { value: 'high', label: '높음' },
]
const DEFAULT_CORNERS: TalkCorner[] = ['story_corner', 'topic_talk']
const DEFAULT_NEWS_SECTIONS: NewsSection[] = ['general', 'it']
const MAX_FORMAT_OPTIONS = 3

function toggleWithinLimit<T>(current: T[], value: T): T[] {
  if (current.includes(value)) return current.filter((item) => item !== value)
  if (current.length >= MAX_FORMAT_OPTIONS) return current
  return [...current, value]
}

const fieldLabelClass = 'text-[13px] font-medium text-label'
const textInputClass =
  'h-10 w-full rounded-lg border border-field-border bg-field-bg px-3.5 text-base text-text placeholder:text-field-placeholder md:text-[13px]'
const selectInputClass =
  'h-10 w-full appearance-none rounded-lg border border-field-border bg-field-bg pl-3.5 pr-9 text-[13px] text-text'
const errorTextClass = 'block text-xs text-danger'

function SelectArrow() {
  return (
    <span className="pointer-events-none absolute right-3.5 top-1/2 -translate-y-1/2 text-base text-text-muted">
      ▾
    </span>
  )
}

function Chips<T extends string>({
  options,
  value,
  onChange,
}: {
  options: { value: T; label: string }[]
  value: T
  onChange: (value: T) => void
}) {
  return (
    <div className="flex flex-wrap gap-2">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
          className={
            value === option.value
              ? 'rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-white'
              : 'rounded-xl bg-chip-bg px-3.5 py-2 text-xs font-medium text-chip-text'
          }
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

interface PersonaFormStepProps {
  format: StationFormat
  // 내 DJ로 시작하면(#437) DJ 칸 대신 그 DJ의 요약을 보여주고 방송 정보만 받는다.
  // 넘겨주는 form은 그 DJ의 값이고, 목소리만 저장한 목소리를 더는 쓸 수 없을 때 새로 고른 것이다
  savedDj?: SavedPersona | null
  backLabel?: string
  onBack: () => void
  onSubmit: (form: PersonaForm, station: StationInfo) => void
  serverErrors?: Record<string, string>
}

export function PersonaFormStep({
  format, savedDj = null, backLabel = '← 형식 다시 고르기', onBack, onSubmit, serverErrors = {},
}: PersonaFormStepProps) {
  const [voices, setVoices] = useState<Voice[]>([])
  const [formality, setFormality] = useState<Formality>('polite')
  const [energy, setEnergy] = useState<Energy>('low')
  const [humor, setHumor] = useState<Humor>('rare')
  const [voice, setVoice] = useState('')
  const [musicTaste, setMusicTaste] = useState<string[]>([])
  const [djName, setDjName] = useState('')
  const [hostNote, setHostNote] = useState('')
  const [voiceError, setVoiceError] = useState('')
  const [voiceAttempt, setVoiceAttempt] = useState(0)
  const [broadcastMinutes, setBroadcastMinutes] = useState(30)
  const [topic, setTopic] = useState('')
  const [firstSong, setFirstSong] = useState<FirstSongValue>(EMPTY_FIRST_SONG)
  const [corners, setCorners] = useState<TalkCorner[]>(DEFAULT_CORNERS)
  const [newsSections, setNewsSections] = useState<NewsSection[]>(DEFAULT_NEWS_SECTIONS)
  const [intensity, setIntensity] = useState<Intensity>('mid')
  const [errors, setErrors] = useState<Record<string, string>>({})
  // 저장한 DJ의 목소리를 엔진이 더는 갖고 있지 않으면 이번 방송의 목소리를 직접 고른다 (DJ를 바꾸면 다시 고른다)
  const [replacement, setReplacement] = useState<{ djId: string; voice: string } | null>(null)
  const savedVoiceGone = !!savedDj && voices.length > 0 && !voices.some((item) => item.id === savedDj.persona.voice)
  const chosenVoice = !savedDj ? voice
    : !savedVoiceGone ? savedDj.persona.voice
    : replacement?.djId === savedDj.id ? replacement.voice : ''

  useEffect(() => {
    let cancelled = false
    getVoices().then((result) => {
      if (cancelled) return
      setVoices(result)
      setVoiceError('')
      setVoice((current) => current || defaultVoiceId(result))
      if (result.length === 0) setVoiceError('사용 가능한 목소리가 없어요.')
    }).catch((error: unknown) => {
      if (!cancelled) setVoiceError(error instanceof Error ? error.message : '목소리를 불러오지 못했어요.')
    })
    return () => {
      cancelled = true
    }
  }, [voiceAttempt])

  const toggleGenre = (genre: string) => {
    setMusicTaste((prev) => {
      if (prev.includes(genre)) return prev.filter((item) => item !== genre)
      if (prev.length >= MAX_MUSIC_TASTE) return prev
      return [...prev, genre]
    })
  }

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault()
    const nextErrors: Record<string, string> = {}
    if (!chosenVoice) nextErrors.voice = '목소리를 선택해주세요'
    if (djName.trim().length > 20) nextErrors.djName = 'DJ 이름은 20자 이하로 입력해주세요'
    if (hostNote.length > 100) nextErrors.hostNote = '100자 이하로 입력해주세요'
    if (topic.length > 60) nextErrors.topic = '60자 이하로 입력해주세요'
    if (format === 'talk' && corners.length < 2) nextErrors.corners = '본 코너를 2~3개 골라주세요'
    if (format === 'news' && newsSections.length < 2) nextErrors.newsSections = '분야를 2~3개 골라주세요'
    const firstSongProblem = firstSongError(firstSong)
    if (firstSongProblem) nextErrors.firstSongUrl = firstSongProblem
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length > 0) return

    onSubmit(
      savedDj ? {
        style: savedDj.persona.style,
        musicTaste: savedDj.persona.musicTaste,
        voice: chosenVoice,
        djName: savedDj.persona.djName,
      } : {
        style: { formality, energy, humor },
        musicTaste,
        voice,
        djName: djName.trim() || undefined,
        hostNote: hostNote.trim() || undefined,
      },
      {
        broadcastMinutes,
        topic: topic.trim() || undefined,
        firstSongUrl: firstSongUrl(firstSong) ?? undefined,
        format,
        intensity,
        corners: format === 'talk' ? corners : undefined,
        newsSections: format === 'news' ? newsSections : undefined,
      },
    )
  }

  return (
    <form onSubmit={handleSubmit} className="flex w-full flex-col gap-5">
      <div className="flex flex-col gap-1">
        <button type="button" onClick={onBack} className="self-start text-xs text-text-muted">
          {backLabel}
        </button>
        <h1 className="text-[22px] font-semibold text-text">방송 시작하기</h1>
        <p className="text-[13px] text-text-muted">
          {savedDj ? '이번 방송의 정보를 정하면 DJ를 확인하는 단계로 넘어가요'
            : 'DJ 스타일을 고르면 AI가 어울리는 캐릭터 초안을 만들어드려요'}
        </p>
      </div>

      {format === 'talk' && (
        <div className="flex flex-col gap-2">
          <span className={fieldLabelClass}>본 코너 선택 (중복 선택 가능)</span>
          <div className="flex flex-wrap gap-2">
            {CORNER_OPTIONS.map((option) => {
              const active = corners.includes(option.value)
              const disabled = !active && corners.length >= MAX_FORMAT_OPTIONS
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={active}
                  disabled={disabled}
                  onClick={() => setCorners((prev) => toggleWithinLimit(prev, option.value))}
                  className={
                    active
                      ? 'rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-white'
                      : 'rounded-xl bg-chip-bg px-3.5 py-2 text-xs font-medium text-chip-text disabled:opacity-40'
                  }
                >
                  {option.label}
                </button>
              )
            })}
          </div>
          <span className={errorTextClass}>{errors.corners || ' '}</span>
        </div>
      )}

      {/* 뉴스 형식은 고를 수 없다(#404) — 형식 선택에 뉴스를 되살리면 이 분야 칩도 다시 보인다 */}
      {format === 'news' && (
        <div className="flex flex-col gap-2">
          <span className={fieldLabelClass}>분야 (2~3개)</span>
          <div className="flex flex-wrap gap-2">
            {NEWS_SECTION_OPTIONS.map((option) => {
              const active = newsSections.includes(option.value)
              const disabled = !active && newsSections.length >= MAX_FORMAT_OPTIONS
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={active}
                  disabled={disabled}
                  onClick={() => setNewsSections((prev) => toggleWithinLimit(prev, option.value))}
                  className={
                    active
                      ? 'rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-white'
                      : 'rounded-xl bg-chip-bg px-3.5 py-2 text-xs font-medium text-chip-text disabled:opacity-40'
                  }
                >
                  {option.label}
                </button>
              )
            })}
          </div>
          <span className={errorTextClass}>{errors.newsSections || ' '}</span>
        </div>
      )}

      {format !== 'news' && (
        <div className="flex flex-col gap-2">
          <span className={fieldLabelClass}>채팅 반영 정도</span>
          <div className="flex flex-wrap gap-2">
            {INTENSITY_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                aria-pressed={intensity === option.value}
                onClick={() => setIntensity(option.value)}
                className={
                  intensity === option.value
                    ? 'rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-white'
                    : 'rounded-xl bg-chip-bg px-3.5 py-2 text-xs font-medium text-chip-text'
                }
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="h-px bg-border" />

      {savedDj && (
        <div className="flex flex-col gap-2">
          <span className={fieldLabelClass}>함께할 DJ</span>
          <div className="rounded-lg border border-field-border bg-field-bg px-4 py-3">
            <DjSummary dj={savedDj} />
          </div>
          {savedVoiceGone && (
            <label className="flex flex-col gap-1.5">
              <span className="text-xs text-danger">이 DJ의 목소리를 더는 쓸 수 없어요. 이번 방송의 목소리를 골라주세요</span>
              <VoiceSelect
                voices={voices}
                value={chosenVoice}
                onChange={(id) => setReplacement({ djId: savedDj.id, voice: id })}
                label="목소리"
              />
            </label>
          )}
          <span className={errorTextClass}>{errors.voice || voiceError || ' '}</span>
          {voiceError && <button type="button" onClick={() => setVoiceAttempt((value) => value + 1)}>목소리 다시 불러오기</button>}
        </div>
      )}

      {!savedDj && (
        <>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <div className="flex flex-col gap-2">
            <span className={fieldLabelClass}>말투</span>
            <Chips options={FORMALITY_OPTIONS} value={formality} onChange={setFormality} />
          </div>

          <div className="flex flex-col gap-2">
            <span className={fieldLabelClass}>에너지</span>
            <Chips options={ENERGY_OPTIONS} value={energy} onChange={setEnergy} />
          </div>

          <div className="flex flex-col gap-2">
            <span className={fieldLabelClass}>유머</span>
            <Chips options={HUMOR_OPTIONS} value={humor} onChange={setHumor} />
          </div>
        </div>

        <label className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>목소리</span>
          <VoiceSelect voices={voices} value={voice} onChange={setVoice} />
          <span className={errorTextClass}>{errors.voice || serverErrors['form.voice'] || voiceError || ' '}</span>
          {voiceError && <button type="button" onClick={() => setVoiceAttempt((value) => value + 1)}>목소리 다시 불러오기</button>}
        </label>

        <div className="flex flex-col gap-2">
          <span className={fieldLabelClass}>선곡 취향 (최대 {MAX_MUSIC_TASTE}개)</span>
          <div className="flex flex-wrap gap-2">
            {GENRE_OPTIONS.map((genre) => {
              const active = musicTaste.includes(genre)
              const disabled = !active && musicTaste.length >= MAX_MUSIC_TASTE
              return (
                <button
                  key={genre}
                  type="button"
                  aria-pressed={active}
                  disabled={disabled}
                  onClick={() => toggleGenre(genre)}
                  className={
                    active
                      ? 'rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-white'
                      : 'rounded-xl bg-chip-bg px-3.5 py-2 text-xs font-medium text-chip-text disabled:opacity-40'
                  }
                >
                  {genre}
                </button>
              )
            })}
          </div>
        </div>

        <label className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>DJ 이름 (선택, 비우면 AI가 제안해요)</span>
          <input
            type="text"
            value={djName}
            onChange={(event) => setDjName(event.target.value)}
            placeholder="예: 새벽"
            maxLength={20}
            className={textInputClass}
          />
          <span className={errorTextClass}>{errors.djName || serverErrors['form.dj_name'] || ' '}</span>
        </label>

        <label className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>원하는 DJ (선택)</span>
          <textarea
            value={hostNote}
            onChange={(event) => setHostNote(event.target.value)}
            placeholder="예: 공부하는 사람 옆에 조용히 있어 주는 DJ"
            maxLength={100}
            rows={2}
            className="h-16 w-full resize-none rounded-lg border border-field-border bg-field-bg px-3.5 py-2.5 text-base text-text placeholder:text-field-placeholder md:text-[13px]"
          />
          <span className={errors.hostNote ? errorTextClass : 'block text-xs text-text-muted'}>
            {errors.hostNote || serverErrors['form.host_note'] || `${hostNote.length}/100`}
          </span>
        </label>
        </>
      )}

      <div className="h-px bg-border" />

      <FirstSongField
        value={firstSong}
        onChange={(next) => {
          setFirstSong(next)
          setErrors(({ firstSongUrl: _cleared, ...rest }) => rest)
        }}
        error={errors.firstSongUrl}
      />

      <label className="flex flex-col gap-1.5">
        <span className={fieldLabelClass}>방송 시간</span>
        <div className="relative">
          <select
            value={broadcastMinutes}
            onChange={(event) => setBroadcastMinutes(Number(event.target.value))}
            className={selectInputClass}
          >
            {BROADCAST_MINUTES_OPTIONS.map((minutes) => (
              <option key={minutes} value={minutes}>
                {minutes}분
              </option>
            ))}
          </select>
          <SelectArrow />
        </div>
      </label>

      <label className="flex flex-col gap-1.5">
        <span className={fieldLabelClass}>오늘의 주제 (선택, 비우면 AI가 정해요)</span>
        <input
          type="text"
          value={topic}
          onChange={(event) => setTopic(event.target.value)}
          placeholder="예: 시험 기간을 버티는 나만의 방법"
          maxLength={60}
          className={textInputClass}
        />
        <span className={errorTextClass}>{errors.topic || ' '}</span>
      </label>

      <button
        type="submit"
        disabled={voices.length === 0 || !chosenVoice || !!voiceError}
        className="mt-2 self-start rounded-md bg-primary px-5 py-3 text-sm font-semibold text-white"
      >
        {savedDj ? '다음' : '방송 시작하기'}
      </button>
    </form>
  )
}
