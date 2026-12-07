import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { logoutSession } from '@/shared/api'
import { clearAccessToken } from '@/shared/authToken'
import type { AuthUser } from '@/shared/types'
import { getMyStation } from '@/routes/station-create/api'

export function useLogout() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  return async () => {
    // 게스트가 나가면 서버가 계정과 함께 진행 중인 그 게스트의 방송도 끈다 — 모르고 끄지 않게 한 번 묻는다
    if (queryClient.getQueryData<AuthUser>(['me'])?.isGuest) {
      const live = await getMyStation().catch(() => null)
      if (live && !window.confirm('나가면 진행 중인 내 방송도 함께 종료돼요. 나갈까요?')) return
    }
    try {
      await logoutSession()
    } catch {
      // 서버에 알리지 못해도 이 기기에서는 로그아웃한다 (게스트 계정은 남을 수 있음)
    }
    clearAccessToken()
    // 내 정보만이 아니라 알림·내 방송·좋아요처럼 계정마다 다른 캐시를 모두 버린다 —
    // 다음에 로그인한 사람에게 앞 사람의 알림 수나 "내 방송으로 가기"가 잠깐 보인다 (#366)
    queryClient.clear()
    navigate('/login')
  }
}
