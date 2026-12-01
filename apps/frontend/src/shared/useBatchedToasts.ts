// 화면 알림을 쌓지 않고 띄운다 — 사이드바 댓글 알림과 청취 화면의 방송 알림이 같이 쓴다
import { useCallback, useEffect, useRef, useState } from 'react'

// 탭이 가려진 동안(다른 창 뒤, 최소화, 다른 탭) 생긴 알림은 모아 두었다가 돌아왔을 때 띄운다.
// 가려진 동안에는 조회와 애니메이션이 멈춰 있다가 돌아오는 순간 여러 개가 한꺼번에 쌓여 떴다.
// 한 번에 여러 개가 오면 하나로 묶는다 ("새 알림 3개") — merge는 컴포넌트 밖에 두어 바뀌지 않게 한다
export function useBatchedToasts<T extends { id: string }>(merge: (items: T[]) => T) {
  const [toasts, setToasts] = useState<T[]>([])
  const pending = useRef<T[]>([])

  const flush = useCallback(() => {
    if (document.hidden || pending.current.length === 0) return
    const items = pending.current
    pending.current = []
    setToasts((prev) => [...prev, items.length === 1 ? items[0] : merge(items)])
  }, [merge])

  useEffect(() => {
    document.addEventListener('visibilitychange', flush)
    return () => document.removeEventListener('visibilitychange', flush)
  }, [flush])

  const push = useCallback((items: T[]) => {
    if (items.length === 0) return
    pending.current.push(...items)
    flush()
  }, [flush])

  const dismiss = useCallback((id: string) => setToasts((prev) => prev.filter((toast) => toast.id !== id)), [])

  return { toasts, push, dismiss }
}
