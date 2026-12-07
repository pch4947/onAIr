// 내 사연이 방송에 나간 순간을 잡아 화면 알림으로 만든다 (#324). 설정에서 끌 수 있다.
// 채팅과 신청곡은 알리지 않는다 (#430)
import { useEffect, useRef } from 'react'
import { useBatchedToasts } from '@/shared/useBatchedToasts'
import type { RequestRecord } from '@/shared/types'

const TOAST_MS = 4000
// v2 사연은 reflected, v1은 멘트가 끝까지 나간 played
const AIRED = new Set(['reflected', 'played'])

export interface AiredToast {
  id: string
  title: string
  detail: string
}

// 한 멘트가 내 사연 여러 건을 함께 읽으면 알림도 한꺼번에 생긴다 — 쌓지 않고 하나로 묶는다
const mergeAired = (items: AiredToast[]): AiredToast => ({
  id: items.map((item) => item.id).join('+'),
  title: `내 사연 ${items.length}개가 방송에 나왔어요`,
  detail: `${items[0].detail} 외 ${items.length - 1}개`,
})

export function useAiredToasts(requests: RequestRecord[] | undefined, enabled: boolean) {
  const { toasts, push, dismiss } = useBatchedToasts(mergeAired)
  const seen = useRef<Map<string, string> | null>(null)

  useEffect(() => {
    if (!requests) return
    const previous = seen.current
    seen.current = new Map(requests.map((item) => [item.id, item.status]))
    // 처음 받은 목록은 이미 지난 일이다 — 이후에 방송된 것만 알린다
    if (!previous || !enabled) return
    const fresh = requests.filter((item) => item.mine && item.kind === 'message'
      && AIRED.has(item.status) && !AIRED.has(previous.get(item.id) ?? ''))
    push(fresh.map((item) => ({
      id: `${item.id}-${item.status}`,
      title: '내 사연이 방송에 나왔어요',
      detail: item.prompt,
    })))
  }, [requests, enabled, push])

  // 먼저 뜬 것부터 하나씩 지운다
  useEffect(() => {
    if (!toasts.length) return
    const timer = setTimeout(() => dismiss(toasts[0].id), TOAST_MS)
    return () => clearTimeout(timer)
  }, [toasts, dismiss])

  return { toasts, dismiss }
}
