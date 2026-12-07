// 청취 화면 자막 (#435) — 최근 멘트 대본을 받아 두고, 재생 위치에 맞는 줄을 고른다.
// 대본은 송출 지연(약 5초)만큼 소리보다 먼저 오지만, 줄은 재생 위치로 고르므로 소리보다 먼저 보이지 않는다
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useRealtimePollInterval } from '@/realtime/store'
import { getCaptions } from '@/shared/api'
import { captionAt, type CaptionLine } from '@/routes/listen/captions'

// 웹소켓이 끊겼을 때만 이 주기로 묻는다. 대본은 소리보다 몇 초 먼저 오므로 이 정도면 늦지 않는다
const CAPTION_POLL_INTERVAL_MS = 3000
const TICK_MS = 200

export function useCaptionLine(
  stationId: string | undefined,
  getPlayingTime: () => number | null,
  enabled: boolean,
): CaptionLine | null {
  const pollMs = useRealtimePollInterval(CAPTION_POLL_INTERVAL_MS)
  const captionsQuery = useQuery({
    queryKey: ['captions', stationId],
    queryFn: () => getCaptions(stationId!),
    enabled: Boolean(stationId) && enabled,
    refetchInterval: enabled ? pollMs : false,
  })
  const captions = captionsQuery.data?.captions
  const [line, setLine] = useState<CaptionLine | null>(null)

  useEffect(() => {
    if (!enabled || !captions?.length) return
    const update = () => {
      const playingMs = getPlayingTime()
      const next = playingMs === null ? null : captionAt(captions, playingMs)
      setLine((previous) => (previous?.key === next?.key ? previous : next))
    }
    update()
    const timer = setInterval(update, TICK_MS)
    return () => clearInterval(timer)
  }, [captions, enabled, getPlayingTime])

  return enabled && captions?.length ? line : null
}
