// 00b_Main_방송 시작하기 — 선택지 폼 + LLM persona 초안 선택 흐름 (이슈 #66)
// 내 DJ(#437): 형식 다음에 새 DJ / 전에 함께한 DJ를 고른다. 내 DJ로 하면 초안을 만들지 않고 방송 정보만 받아 바로 다듬는다

import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { DjSelectStep } from '@/routes/station-create/DjSelectStep'
import { DraftLoadingStep } from '@/routes/station-create/DraftLoadingStep'
import { DraftSelectStep } from '@/routes/station-create/DraftSelectStep'
import { FormatSelectStep } from '@/routes/station-create/FormatSelectStep'
import { PersonaEditStep } from '@/routes/station-create/PersonaEditStep'
import { PersonaFormStep } from '@/routes/station-create/PersonaFormStep'
import { createStation, generatePersonaDrafts, getStation, listMyPersonas } from '@/routes/station-create/api'
import { StationApiError } from '@/routes/station-create/client'
import type { StationResult } from '@/routes/station-create/client'
import { randomId } from '@/shared/randomId'
import type { Persona, PersonaForm, SavedPersona, StationFormat, StationInfo } from '@/shared/types'

type Step = 'format' | 'dj' | 'form' | 'loading' | 'drafts' | 'edit' | 'submitting' | 'waiting'

// 아직 기다릴 것이 있는 상태 — 준비 중이거나, 시작했지만 재생할 오디오가 없는 동안.
// 끝나는 중·끝난 방송은 hls_ready가 false라서 "시작했지만 준비 중"과 섞이면 조회가 끝나지 않는다 (#366)
const isWaiting = (station: StationResult) =>
  station.status === 'preparing' || (station.status === 'started' && !station.hls_ready)
const isReady = (station: StationResult) => station.status === 'started' && station.hls_ready

interface StationCreateModalProps {
  onClose: () => void
  // 마이페이지의 "이 DJ로 방송 시작" — 형식을 고른 뒤 DJ 고르기를 건너뛴다
  initialDj?: SavedPersona
}

export function StationCreateModal({ onClose, initialDj }: StationCreateModalProps) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [step, setStep] = useState<Step>('format')
  const savedDjs = useQuery({ queryKey: ['my-personas'], queryFn: listMyPersonas })
  // 못 불러오면 새 DJ 만들기로만 간다 — 내 DJ 목록 때문에 방송을 못 만들면 안 된다
  const offerSavedDjs = !savedDjs.isError && (savedDjs.isPending || savedDjs.data.length > 0)
  const [savedDj, setSavedDj] = useState<SavedPersona | null>(initialDj ?? null)
  const [selectedFormat, setSelectedFormat] = useState<StationFormat>('talk')
  const [form, setForm] = useState<PersonaForm | null>(null)
  const [stationInfo, setStationInfo] = useState<StationInfo | null>(null)
  const [drafts, setDrafts] = useState<Persona[]>([])
  const [selected, setSelected] = useState<Persona | null>(null)
  const [submitError, setSubmitError] = useState('')
  const [formErrors, setFormErrors] = useState<Record<string, string>>({})
  const [station, setStation] = useState<StationResult | null>(null)
  const [pollError, setPollError] = useState('')
  // 409: 이미 진행 중인 내 방송 — 그 방송으로 안내한다
  const [existingStationId, setExistingStationId] = useState<string | null>(null)
  const retry = useRef<{ body: string; key: string } | null>(null)

  useEffect(() => {
    if (!station || !isWaiting(station)) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const result = await getStation(station.station_id, controller.signal)
        if (!controller.signal.aborted) {
          setStation(result)
          setPollError('')
        }
      } catch (error) {
        if (!controller.signal.aborted) setPollError(error instanceof Error ? error.message : '상태를 확인하지 못했어요.')
      }
    }, 2000)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [station])

  const loadDrafts = async (nextForm: PersonaForm, failureStep: 'form' | 'drafts') => {
    setSubmitError('')
    setFormErrors({})
    setStep('loading')
    try {
      setDrafts(await generatePersonaDrafts(nextForm))
      setStep('drafts')
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : '초안을 만들지 못했어요.')
      if (error instanceof StationApiError && error.errors.length) {
        setFormErrors(Object.fromEntries(error.errors.map((item) => [item.field, item.reason])))
        setStep('form')
      } else setStep(failureStep)
    }
  }

  const handleFormSubmit = async (nextForm: PersonaForm, nextStation: StationInfo) => {
    setStationInfo(nextStation)
    if (savedDj) {
      // 저장한 캐릭터를 그대로 다듬는다. 목소리는 저장한 목소리를 못 쓸 때 폼에서 새로 고른 것일 수 있다
      setSelected({ ...savedDj.persona, voice: nextForm.voice })
      setSubmitError('')
      setStep('edit')
      return
    }
    setForm(nextForm)
    await loadDrafts(nextForm, 'form')
  }

  const handleRegenerate = async () => {
    if (!form) return
    await loadDrafts(form, 'drafts')
  }

  const handleSelectDraft = (persona: Persona) => {
    setSelected(persona)
    setSubmitError('')
    setStep('edit')
  }

  const handleConfirm = async (persona: Persona) => {
    if (!stationInfo) return
    setSubmitError('')
    setExistingStationId(null)
    setStep('submitting')
    try {
      const input = { ...stationInfo, persona, presetId: savedDj?.id }
      const body = JSON.stringify(input)
      if (!retry.current || retry.current.body !== body) retry.current = { body, key: randomId() }
      const created = await createStation(input, retry.current.key)
      setStation(created)
      setStep('waiting')
      // 같은 채널 지난 방송의 채팅 캐시가 청취 화면에 잠깐 보이지 않게 버린다
      queryClient.removeQueries({ queryKey: ['requests', created.station_id] })
      // 메인의 방송 목록과 "내 방송으로 가기"를 바로 맞춘다
      void queryClient.invalidateQueries({ queryKey: ['stations'] })
      void queryClient.invalidateQueries({ queryKey: ['my-station'] })
      void queryClient.invalidateQueries({ queryKey: ['my-personas'] })
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : '방 만들기에 실패했어요, 잠시 후 다시 시도해주세요')
      if (error instanceof StationApiError && error.status === 409 && error.stationId) setExistingStationId(error.stationId)
      setStep('edit')
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-6">
      <div className="relative w-full max-w-152 rounded-xl bg-surface p-7 shadow-lg">
        <button
          type="button"
          onClick={onClose}
          disabled={step === 'submitting'}
          aria-label="닫기"
          className="absolute right-5 top-5 text-base text-text-muted"
        >
          ×
        </button>

        {step === 'format' && (
          <FormatSelectStep
            initialFormat={selectedFormat}
            onSubmit={(format) => {
              setSelectedFormat(format)
              setStep(savedDj || !offerSavedDjs ? 'form' : 'dj')
            }}
          />
        )}
        {step === 'dj' && (
          <DjSelectStep
            djs={savedDjs.data ?? []}
            isLoading={savedDjs.isPending}
            onBack={() => setStep('format')}
            onNew={() => {
              setSavedDj(null)
              setStep('form')
            }}
            onSelect={(dj) => {
              setSavedDj(dj)
              setStep('form')
            }}
          />
        )}
        <div hidden={step !== 'form'}>
          <PersonaFormStep
            format={selectedFormat}
            savedDj={savedDj}
            backLabel={offerSavedDjs ? '← DJ 다시 고르기' : '← 형식 다시 고르기'}
            onBack={() => setStep(offerSavedDjs ? 'dj' : 'format')}
            onSubmit={handleFormSubmit}
            serverErrors={formErrors}
          />
        </div>
        {(step === 'form' || step === 'drafts') && submitError && <p role="alert" className="text-sm text-danger">{submitError}</p>}
        {step === 'loading' && <DraftLoadingStep />}
        {step === 'drafts' && (
          <DraftSelectStep drafts={drafts} onSelect={handleSelectDraft} onRegenerate={handleRegenerate} />
        )}
        {step === 'waiting' && station && (
          <div className="flex flex-col gap-4" role="status">
            <h2 className="text-lg font-semibold">{station.status === 'rejected' ? '방송을 시작하지 못했어요'
              : isReady(station) ? '방송이 준비됐어요'
              : isWaiting(station) ? '방송을 준비하고 있어요' : '방송이 종료됐어요'}</h2>
            <p className="text-[13px] leading-relaxed text-text-muted">{station.status === 'rejected' ? '선택한 목소리 또는 방송 생성 서비스에 문제가 있어요. 운영자에게 문의해주세요.'
              : !isReady(station) && !isWaiting(station) ? '다른 곳에서 방송을 끝냈어요. 새로 만들려면 창을 닫고 다시 시작해주세요.'
              : station.status === 'preparing' && station.first_song_status === 'preparing'
                ? '첫 노래를 준비하고 있어요. 영상에 따라 몇 분 걸릴 수 있어요.'
              : station.status === 'preparing' ? 'DJ가 방송을 시작할 때까지 기다려주세요.'
              : !station.hls_ready ? 'DJ가 시작됐어요. 재생할 오디오를 준비하고 있어요.' : '청취 화면에서 재생 버튼을 눌러주세요.'}</p>
            {station.first_song_status === 'failed' && station.status !== 'rejected' && (
              <p className="text-xs text-text-muted">첫 노래를 받지 못해서 첫 노래 없이 방송을 시작해요.</p>
            )}
            {pollError && <><p role="alert">{pollError}</p><button type="button" onClick={() => setStation({ ...station })}>상태 다시 확인</button></>}
            {isReady(station) && <button type="button" onClick={() => { onClose(); navigate(`/listen/${station.station_id}`) }}>방송 듣기</button>}
          </div>
        )}
        {(step === 'edit' || step === 'submitting') && selected && (
          <PersonaEditStep
            persona={selected}
            isSubmitting={step === 'submitting'}
            submitError={submitError}
            onBack={() => {
              // 앞서 실패한 방송 만들기의 오류와 "내 방송으로 가기"를 초안 목록까지 끌고 가지 않는다
              setSubmitError('')
              setExistingStationId(null)
              setStep(savedDj ? 'form' : 'drafts')
            }}
            onConfirm={handleConfirm}
            {...(savedDj ? { title: 'DJ를 확인해주세요', backLabel: '이전',
              subtitle: '수정한 내용은 내 DJ에도 저장돼요. 방송 중에는 바뀌지 않아요' } : {})}
          />
        )}
        {step === 'edit' && existingStationId && (
          <div className="mt-3 flex justify-end">
            <button
              type="button"
              onClick={() => { onClose(); navigate(`/listen/${existingStationId}`) }}
              className="rounded-md bg-primary px-4.5 py-2.5 text-xs font-semibold text-white"
            >
              내 방송으로 가기
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
