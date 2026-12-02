// 청취자 투표로 지금 나오는 곡 넘기기 (#405) — 곡이 나가는 동안 "넘기기" 버튼과 누른 수/필요한 수.
// 지금 듣는 사람 절반 이상(방장은 혼자)이 누르면 넘긴다. 곡 시작 5초 뒤부터 끝나기 30초 전까지만 누를 수 있다

import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isUnauthorizedError, LoginExpiredNotice } from '@/routes/listen/LoginExpiredNotice'
import { useRealtimePollInterval } from '@/realtime/store'
import { ApiError, getSkipStatus, voteSkip } from '@/shared/api'

const SKIP_POLL_INTERVAL_MS = 3000
const SKIPPED_NOTICE_MS = 6000

export function SkipCard({ stationId, userId }: { stationId: string; userId?: string }) {
  const cache = useQueryClient()
  const queryKey = ['skip', stationId, userId]
  const pollMs = useRealtimePollInterval(SKIP_POLL_INTERVAL_MS)
  const skipQuery = useQuery({
    queryKey,
    queryFn: () => getSkipStatus(stationId),
    enabled: Boolean(stationId && userId),
    refetchInterval: pollMs,
  })
  const status = skipQuery.data
  const song = status?.song ?? null

  // 누를 수 있는 때는 서버 시각으로 온 opensAt·closesAt을 기기 시계로 옮겨 스스로 판정한다 — 그 순간에는 웹소켓 알림이 없다
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  const serverNow = status ? status.serverTime + (now - skipQuery.dataUpdatedAt) / 1000 : 0

  // 서버가 알려 주는 "방금 넘긴 곡"이 바뀌는 순간 "넘겼어요"를 잠깐 띄운다. 넘기는 중을 거치지 않고 바로 넘어갈 수도 있다.
  // 처음 받은 값은 기준으로만 쓴다 — 이미 넘긴 뒤에 들어온 청취자에게는 띄우지 않는다
  const lastSkipped = useRef<string | null | undefined>(undefined)
  const [skippedNotice, setSkippedNotice] = useState(false)
  useEffect(() => {
    if (!status) return
    const skipped = status.skipped?.segmentId ?? null
    if (lastSkipped.current !== undefined && skipped && skipped !== lastSkipped.current) setSkippedNotice(true)
    lastSkipped.current = skipped
  }, [status])
  useEffect(() => {
    if (!skippedNotice) return
    const timer = setTimeout(() => setSkippedNotice(false), SKIPPED_NOTICE_MS)
    return () => clearTimeout(timer)
  }, [skippedNotice])

  const skipMutation = useMutation({
    mutationFn: (segmentId: string) => voteSkip(stationId, segmentId),
    onSuccess: (data) => cache.setQueryData(queryKey, data),
    // 409(곡이 바뀜·이미 넘기는 중)면 지금 상태를 다시 받는다
    onError: () => cache.invalidateQueries({ queryKey }),
  })
  // 요청 결과는 그 요청을 보낸 곡일 때만 쓴다 — 다음 곡에 이전 곡의 오류가 남지 않게
  const forThisSong = Boolean(song) && skipMutation.variables === song?.segmentId

  if (skippedNotice) {
    return (
      <p role="status" className="mx-3 mt-3 shrink-0 rounded-md bg-primary-soft px-3 py-2.5 text-[12px] font-semibold text-primary">
        청취자 투표로 곡을 넘겼어요
      </p>
    )
  }
  if (!status || !song) return null
  const skipping = status.state === 'skipping'
  const open = !skipping && status.opensAt !== undefined && status.closesAt !== undefined
    && status.opensAt <= serverNow && serverNow <= status.closesAt
  if (!open && !skipping) return null

  const pending = forThisSong && skipMutation.isPending
  const failed = forThisSong && skipMutation.isError
    && !(skipMutation.error instanceof ApiError && skipMutation.error.status === 409)
  const label = [song.title, song.artist].filter(Boolean).join(' · ')
  return (
    <section aria-label="곡 넘기기" className="mx-3 mt-3 flex shrink-0 flex-col gap-2 rounded-md bg-primary-soft px-3 py-2.5 text-[11px]">
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-primary">지금 곡 넘기기</span>
        <span className="tabular-nums text-text-muted" aria-label={`넘기기 ${status.votes ?? 0}표, ${status.needed ?? 1}표가 모이면 넘어가요`}>
          {status.votes ?? 0}/{status.needed ?? 1}
        </span>
      </div>
      <div className="flex items-center justify-between gap-3">
        <p className="min-w-0 truncate text-[13px] font-semibold text-text">{label || '지금 나오는 곡'}</p>
        {skipping ? (
          <span role="status" className="shrink-0 text-text-muted">넘기는 중이에요…</span>
        ) : (
          <button
            type="button"
            aria-pressed={Boolean(status.mine)}
            disabled={Boolean(status.mine) || pending}
            onClick={() => skipMutation.mutate(song.segmentId)}
            className={`shrink-0 rounded-md border px-3 py-1.5 text-xs font-semibold ${
              status.mine ? 'border-primary bg-primary text-white' : 'border-border bg-surface text-text disabled:opacity-60'
            }`}
          >
            {status.mine ? '넘기기 누름' : '넘기기'}
          </button>
        )}
      </div>
      {failed && (isUnauthorizedError(skipMutation.error)
        ? <LoginExpiredNotice />
        : <p role="alert" className="text-danger">넘기기를 보내지 못했어요. 다시 눌러 주세요.</p>)}
    </section>
  )
}
