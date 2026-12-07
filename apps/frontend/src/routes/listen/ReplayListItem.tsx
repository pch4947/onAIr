import { useState } from 'react'
import { useVodPlayback } from '@/player/useVodPlayback'
import type { ReplaySession } from '@/shared/types'

function formatDuration(totalSeconds: number): string {
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

function formatDateTime(iso: string): string {
  const date = new Date(iso)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}.${pad(date.getMonth() + 1)}.${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

interface ReplayListItemProps {
  replay: ReplaySession
  apiBase: string
  onDelete?: (replay: ReplaySession) => void
}

export function ReplayListItem({ replay, apiBase, onDelete }: ReplayListItemProps) {
  const [isPlaying, setIsPlaying] = useState(false)
  const vodUrl = isPlaying ? new URL(replay.vodUrl, apiBase).href : null
  const { audioRef, error } = useVodPlayback(vodUrl)
  // 방송 제목은 메인 화면 방송 목록과 같게 — 주제, 없으면 "DJ 이름의 방송". 둘 다 없는 예전 방송은 날짜를 제목 자리에 둔다 (#442)
  const title = replay.topic || (replay.djName ? `${replay.djName}의 방송` : null)

  return (
    <li className="flex flex-col gap-2 rounded-md border border-field-border bg-field-bg px-3.5 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-1">
          <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-semibold text-text">
            {/* 긴 주제는 두 줄까지 — 한 줄로 묶으면 좁은 화면에서 칸이 넓어져 버튼이 밀려난다 */}
            <span className="line-clamp-2 break-keep wrap-break-word">{title ?? formatDateTime(replay.startedAt)}</span>
            {replay.ongoing && (
              <span className="shrink-0 rounded-full bg-live px-3 py-0.5 text-[10px] font-semibold tracking-wide text-white">
                LIVE
              </span>
            )}
          </span>
          <span className="text-[11px] text-text-muted">
            {[replay.djName && `DJ ${replay.djName}`, title && formatDateTime(replay.startedAt), formatDuration(replay.durationSeconds)]
              .filter(Boolean).join(' · ')}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-2.5">
          <button
            type="button"
            onClick={() => setIsPlaying((prev) => !prev)}
            className="rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-white"
          >
            {isPlaying ? '닫기' : '▶ 재생'}
          </button>
          {onDelete && (
            <button
              type="button"
              onClick={() => onDelete(replay)}
              className="rounded-md bg-danger px-2.5 py-1.5 text-xs font-semibold text-white"
            >
              삭제
            </button>
          )}
        </div>
      </div>
      {isPlaying && <audio ref={audioRef} controls className="w-full" />}
      {isPlaying && error && <p className="text-[11px] text-danger">{error}</p>}
    </li>
  )
}
