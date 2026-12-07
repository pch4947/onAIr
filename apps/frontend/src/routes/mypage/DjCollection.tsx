// 05_MyPage — 내 DJ (#437): 방송에 썼던 DJ를 보고, 수정하고, 지우고, 그 DJ로 다시 방송한다

import { useState } from 'react'
import type { ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { deleteMyPersona, listMyPersonas, updateMyPersona } from '@/routes/station-create/api'
import { StationApiError } from '@/routes/station-create/client'
import { DjSummary } from '@/routes/station-create/DjSummary'
import { PersonaEditStep } from '@/routes/station-create/PersonaEditStep'
import { StationCreateModal } from '@/routes/station-create/StationCreateModal'
import type { Persona, SavedPersona } from '@/shared/types'

const QUERY_KEY = ['my-personas']

function errorText(error: unknown, fallback: string) {
  if (error instanceof StationApiError && error.status === 404) return '이미 지운 DJ예요'
  return error instanceof Error ? error.message : fallback
}

// 자세히 (#441) — 항목 이름과 내용을 나누고, 항목마다 생김새를 달리해 한눈에 읽히게 한다.
// 데스크톱은 이름을 왼쪽 칸에, 모바일은 내용 위에 둔다. 선곡 취향 태그는 청취 화면 DJ 정보 창(DjInfoModal)과 같게
const textClass = 'text-sm leading-relaxed text-text break-keep wrap-break-word'

function DetailRow({ label, empty, children }: { label: string; empty: boolean; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2 py-3.5 md:grid md:grid-cols-[88px_minmax(0,1fr)] md:gap-6">
      <dt className="text-xs font-semibold text-label md:pt-0.5">{label}</dt>
      <dd className="min-w-0">{empty ? <p className="text-sm text-text-muted">없음</p> : children}</dd>
    </div>
  )
}

function DjDetail({ persona }: { persona: Persona }) {
  return (
    <dl className="flex flex-col divide-y divide-border border-t border-border">
      <DetailRow label="말투 묘사" empty={!persona.tone.trim()}>
        <p className={textClass}>{persona.tone}</p>
      </DetailRow>
      <DetailRow label="선곡 취향" empty={persona.musicTaste.length === 0}>
        <ul className="flex flex-wrap gap-1.5">
          {persona.musicTaste.map((taste, index) => (
            <li key={index} className="rounded-xl bg-primary-soft px-2.5 py-1 text-xs font-semibold text-primary">{taste}</li>
          ))}
        </ul>
      </DetailRow>
      <DetailRow label="예시 멘트" empty={persona.examples.length === 0}>
        <ul className="flex flex-col gap-2">
          {persona.examples.map((example, index) => (
            <li key={index} className={`rounded-lg bg-field-bg px-3.5 py-2.5 ${textClass}`}>“{example}”</li>
          ))}
        </ul>
      </DetailRow>
      <DetailRow label="입버릇" empty={persona.signaturePhrases.length === 0}>
        <ul className="flex flex-wrap gap-1.5">
          {persona.signaturePhrases.map((phrase, index) => (
            <li key={index} className="rounded-xl bg-chip-bg px-2.5 py-1 text-[13px] font-medium text-chip-text break-keep">“{phrase}”</li>
          ))}
        </ul>
      </DetailRow>
      <DetailRow label="금지 사항" empty={persona.forbidden.length === 0}>
        <ul className="flex list-disc flex-col gap-1 pl-4 marker:text-text-muted">
          {persona.forbidden.map((rule, index) => <li key={index} className={textClass}>{rule}</li>)}
        </ul>
      </DetailRow>
    </dl>
  )
}

const actionClass = 'rounded-md border border-field-border px-3 py-1.5 text-xs font-medium text-text-muted'

export function DjCollection() {
  const queryClient = useQueryClient()
  const query = useQuery({ queryKey: QUERY_KEY, queryFn: listMyPersonas })
  const [openId, setOpenId] = useState<string | null>(null)
  const [editing, setEditing] = useState<SavedPersona | null>(null)
  const [deleting, setDeleting] = useState<SavedPersona | null>(null)
  const [starting, setStarting] = useState<SavedPersona | null>(null)

  const updateMutation = useMutation({
    mutationFn: ({ id, persona }: { id: string; persona: Persona }) => updateMyPersona(id, persona),
    onSuccess: (saved) => {
      queryClient.setQueryData<SavedPersona[]>(QUERY_KEY, (list) => list?.map((item) => (item.id === saved.id ? saved : item)))
      setEditing(null)
    },
    onError: () => void queryClient.invalidateQueries({ queryKey: QUERY_KEY }),
  })

  const deleteMutation = useMutation({
    mutationFn: (dj: SavedPersona) => deleteMyPersona(dj.id),
    onSettled: () => {
      setDeleting(null)
      void queryClient.invalidateQueries({ queryKey: QUERY_KEY })
    },
  })

  // 이미 지워진 DJ(404)는 목록을 다시 불러오면 사라지니 따로 알리지 않는다
  const deleteError = deleteMutation.isError
    && !(deleteMutation.error instanceof StationApiError && deleteMutation.error.status === 404)
    ? errorText(deleteMutation.error, '삭제에 실패했어요, 다시 시도해주세요') : ''

  if (query.isError) return <p className="text-[13px] text-danger">목록을 불러오지 못했어요</p>
  if (query.isPending) return <p className="text-[13px] text-text-muted">불러오는 중...</p>
  if (query.data.length === 0) {
    return <p className="text-[13px] text-text-muted">아직 함께 방송한 DJ가 없어요. 방송을 만들면 그 DJ가 여기에 남아요</p>
  }

  return (
    <div className="flex flex-col gap-4">
      {deleteError && <p role="alert" className="text-[13px] text-danger">{deleteError}</p>}
      <ul className="flex flex-col gap-2.5">
        {query.data.map((dj) => {
          const open = openId === dj.id
          return (
            <li key={dj.id} className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-4">
              <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
                <DjSummary dj={dj} />
                <div className="flex shrink-0 flex-wrap gap-2">
                  <button type="button" aria-expanded={open} onClick={() => setOpenId(open ? null : dj.id)} className={actionClass}>
                    {open ? '접기' : '자세히'}
                  </button>
                  <button type="button" onClick={() => { updateMutation.reset(); setEditing(dj) }} className={actionClass}>
                    수정
                  </button>
                  <button type="button" onClick={() => setDeleting(dj)} className={actionClass}>
                    삭제
                  </button>
                  <button
                    type="button"
                    onClick={() => setStarting(dj)}
                    className="rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-white"
                  >
                    이 DJ로 방송 시작
                  </button>
                </div>
              </div>
              {open && <DjDetail persona={dj.persona} />}
            </li>
          )
        })}
      </ul>

      {editing && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-6">
          <div role="dialog" aria-label="DJ 수정" className="relative w-full max-w-152 rounded-xl bg-surface p-7 shadow-lg">
            <PersonaEditStep
              persona={editing.persona}
              isSubmitting={updateMutation.isPending}
              submitError={updateMutation.isError ? errorText(updateMutation.error, '저장하지 못했어요, 다시 시도해주세요') : ''}
              onBack={() => setEditing(null)}
              onConfirm={(persona) => updateMutation.mutate({ id: editing.id, persona })}
              title="DJ 수정"
              subtitle="다음 방송부터 수정한 DJ로 시작해요. 지금 하고 있는 방송은 바뀌지 않아요"
              backLabel="취소"
              submitLabel="저장"
              submittingLabel="저장 중..."
              showVoice
            />
          </div>
        </div>
      )}

      {deleting && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-6">
          <div role="dialog" aria-label="DJ 삭제" className="flex w-full max-w-100 flex-col gap-4 rounded-xl bg-surface px-7 pb-6 pt-7 shadow-lg">
            <p className="text-lg font-semibold text-text">{deleting.persona.djName} DJ를 지울까요?</p>
            <p className="text-[13px] leading-relaxed text-text-muted">
              내 DJ 목록에서만 사라지고, 이 DJ와 했던 방송의 다시듣기는 그대로 남아요. 되돌릴 수 없어요.
            </p>
            <footer className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setDeleting(null)}
                disabled={deleteMutation.isPending}
                className="rounded-md px-4 py-2.5 text-[13px] font-medium text-text-muted"
              >
                취소
              </button>
              <button
                type="button"
                onClick={() => deleteMutation.mutate(deleting)}
                disabled={deleteMutation.isPending}
                className="rounded-md bg-danger px-5 py-2.5 text-[13px] font-semibold text-white disabled:opacity-60"
              >
                {deleteMutation.isPending ? '삭제 중...' : '삭제'}
              </button>
            </footer>
          </div>
        </div>
      )}

      {starting && <StationCreateModal initialDj={starting} onClose={() => setStarting(null)} />}
    </div>
  )
}
