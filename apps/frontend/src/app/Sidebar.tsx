import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getNotifications, markNotificationRead } from '@/shared/api'
import { getNotificationPath } from '@/shared/notificationLink'
import { useBatchedToasts } from '@/shared/useBatchedToasts'
import { useCurrentUser } from '@/shared/useCurrentUser'
import { BoardIcon, ChevronRightIcon, FlaskIcon, HomeIcon, SettingsIcon, UserIcon } from '@/app/icons'
import type { NotificationItem } from '@/shared/types'
import type { ComponentType } from 'react'

const TOAST_DURATION_MS = 5000
const TOAST_TRANSITION_MS = 200

// 화면에 띄우는 알림 하나. 여러 알림을 묶은 것은 notificationId가 없다
interface ToastItem {
  id: string
  title: string
  description: string
  path: string
  notificationId?: string
}

const toToast = (item: NotificationItem): ToastItem => ({
  id: item.id, title: item.title, description: item.description, path: getNotificationPath(item), notificationId: item.id,
})

// 알림 목록은 최신순이다 — 묶을 때는 가장 최근 것을 앞에 보인다
const mergeToasts = (items: ToastItem[]): ToastItem => ({
  id: `batch-${items[0].id}`,
  title: `새 알림 ${items.length}개가 왔어요`,
  description: `${items[0].description} 외 ${items.length - 1}개`,
  path: '/mypage/notifications',
})

interface NotificationToastProps {
  toast: ToastItem
  onClick: () => void
  onExpire: () => void
}

function NotificationToast({ toast, onClick, onExpire }: NotificationToastProps) {
  const [visible, setVisible] = useState(false)

  useEffect(() => {
    const show = requestAnimationFrame(() => setVisible(true))
    const hide = window.setTimeout(() => setVisible(false), TOAST_DURATION_MS - TOAST_TRANSITION_MS)
    // 지우는 것은 타이머로 한다 — 애니메이션이 끝나는 이벤트에 맡기면, 사라지는 시점이 그려지기 전에 지나간 알림이
    // 그 이벤트를 받지 못해 화면에 계속 남는다
    const expire = window.setTimeout(onExpire, TOAST_DURATION_MS)
    return () => {
      cancelAnimationFrame(show)
      window.clearTimeout(hide)
      window.clearTimeout(expire)
    }
    // 처음 뜰 때 한 번만 시간을 잰다 — onExpire는 부모가 그릴 때마다 새로 만든다
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return (
    <button
      type="button"
      onClick={onClick}
      className={
        (visible ? 'translate-y-0 opacity-100' : '-translate-y-2 opacity-0') +
        ' flex flex-col gap-1 rounded-md border border-primary-soft-border bg-primary-soft px-4 py-3.5 text-left shadow-md transition-all duration-200 ease-out'
      }
    >
      <p className="text-sm font-semibold text-[#1a1a1f]">{toast.title}</p>
      <p className="text-xs text-text-muted">{toast.description}</p>
    </button>
  )
}

export type NavKey = 'main' | 'board' | 'mypage' | 'test' | 'settings'

interface SidebarProps {
  active?: NavKey
  // 모바일에서 채팅을 치는 동안 하단 탭을 숨겨 채팅 칸을 넓힌다 (#308)
  hideMobileNav?: boolean
}

type NavItem = { key: NavKey; label: string; icon: ComponentType<{ className?: string }>; path: string }

const NAV_ITEMS: NavItem[] = [
  { key: 'main', label: '홈 · 방송 선택', icon: HomeIcon, path: '/main' },
  { key: 'board', label: '게시판', icon: BoardIcon, path: '/board' },
  { key: 'test', label: '테스트', icon: FlaskIcon, path: '/test' },
]

// 데스크톱 사이드바 맨 아래에 따로 둔다. 모바일은 마이페이지에서 들어간다
const SETTINGS_ITEM: NavItem = { key: 'settings', label: '설정', icon: SettingsIcon, path: '/settings' }

// 모바일 하단 탭은 홈 로고가 가운데 오도록 3개로 두고, 테스트·설정은 마이페이지 메뉴에 둔다
const MOBILE_NAV_ITEMS: NavItem[] = [
  { key: 'board', label: '게시판', icon: BoardIcon, path: '/board' },
  { key: 'main', label: '홈', icon: HomeIcon, path: '/main' },
  { key: 'mypage', label: '마이페이지', icon: UserIcon, path: '/mypage' },
]

export function Sidebar({ active, hideMobileNav = false }: SidebarProps) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { data: user } = useCurrentUser()
  const name = user?.name ?? ''
  const { toasts, push: pushToasts, dismiss: dismissToast } = useBatchedToasts(mergeToasts)
  const seenIds = useRef<Set<string> | null>(null)
  const notificationsQuery = useQuery({
    queryKey: ['notifications-unread'],
    queryFn: () => getNotifications({ limit: 5 }),
    enabled: Boolean(user),
    refetchInterval: 5000,
  })
  const unreadCount = notificationsQuery.data?.unreadCount ?? 0

  useEffect(() => {
    const notifications = notificationsQuery.data?.notifications
    if (!notifications) return
    if (seenIds.current === null) {
      // 처음 불러올 때 이미 있던 알림은 팝업으로 보여주지 않고, 그 이후 새로 생긴 것만 보여준다.
      seenIds.current = new Set(notifications.map((item) => item.id))
      return
    }
    const fresh = notifications.filter((item) => item.isUnread && !seenIds.current!.has(item.id))
    if (fresh.length === 0) return
    fresh.forEach((item) => seenIds.current!.add(item.id))
    pushToasts(fresh.map(toToast))
  }, [notificationsQuery.data, pushToasts])

  // 모바일에서 설정은 마이페이지 안에서 들어가는 화면이라 하단 탭은 마이페이지를 선택으로 보인다
  const mobileActive: NavKey | undefined = active === 'settings' ? 'mypage' : active

  const renderNavButton = (item: NavItem) => (
    <button
      key={item.key}
      type="button"
      onClick={() => navigate(item.path)}
      className={
        active === item.key
          ? 'flex items-center gap-2 rounded-lg bg-primary px-3 py-2.5 text-left text-xs font-semibold text-white'
          : 'flex items-center gap-2 rounded-lg px-3 py-2.5 text-left text-xs font-semibold text-nav-inactive'
      }
    >
      <item.icon className="size-4.5" />
      {item.label}
    </button>
  )

  const handleToastClick = (toast: ToastItem) => {
    dismissToast(toast.id)
    // 읽음 처리가 끝나면 안 읽은 알림 수를 바로 맞춘다 — 다음 5초 조회까지 배지가 그대로 남지 않게 (#366).
    // 여러 개를 묶은 알림은 알림 목록으로 보내기만 한다
    if (toast.notificationId) {
      markNotificationRead(toast.notificationId)
        .then(() => queryClient.invalidateQueries({ queryKey: ['notifications-unread'] }))
        .catch(() => {})
    }
    navigate(toast.path)
  }

  return (
    <>
      <div className="fixed inset-x-4 top-4 z-50 flex flex-col gap-2 md:inset-x-auto md:right-4 md:w-80">
        {toasts.map((toast) => (
          <NotificationToast
            key={toast.id}
            toast={toast}
            onClick={() => handleToastClick(toast)}
            onExpire={() => dismissToast(toast.id)}
          />
        ))}
      </div>

      {/* 데스크톱: 고정폭 좌측 사이드바. 설정이 맨 아래에 있으므로 긴 페이지에서도 화면 높이에 붙여 둔다 */}
      <aside className="sticky top-0 hidden h-screen w-50 shrink-0 flex-col gap-7 self-start bg-sidebar px-4 py-6 md:flex">
        <button
          type="button"
          onClick={() => navigate('/mypage')}
          aria-label={`${name} · 마이페이지로 이동`}
          className="group flex items-center gap-2 rounded-lg px-1 py-1 text-left hover:bg-white/10"
        >
          <div className="flex size-7 shrink-0 items-center justify-center rounded-full bg-primary-strong text-xs font-semibold text-white">
            {name.charAt(0) || '?'}
          </div>
          <p className="min-w-0 flex-1 truncate text-sm font-semibold text-white">{name}</p>
          {unreadCount > 0 && (
            <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-white text-[10px] font-bold leading-none text-primary">
              {unreadCount > 99 ? '99+' : unreadCount}
            </span>
          )}
          <ChevronRightIcon className="size-4 shrink-0 text-nav-inactive group-hover:text-white" />
        </button>

        <nav className="flex flex-col gap-1">
          {NAV_ITEMS.filter((item) => item.key !== 'test' || user?.isAdmin).map(renderNavButton)}
        </nav>

        <nav aria-label="설정" className="mt-auto flex flex-col gap-1">
          {renderNavButton(SETTINGS_ITEM)}
        </nav>
      </aside>

      {/* 모바일: 하단 탭 바 */}
      <nav className={`fixed inset-x-0 bottom-0 z-40 h-16 items-center justify-around bg-linear-to-r from-[#6f387b]/90 via-[#3f327a]/90 to-[#17727b]/90 px-1 backdrop-blur-md md:hidden ${hideMobileNav ? 'hidden' : 'flex'}`}>
        {MOBILE_NAV_ITEMS.map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => navigate(item.path)}
            className="relative flex flex-1 flex-col items-center gap-0.5 py-1"
          >
            {/* 로고 PNG는 상하 투명 여백이 커서 보이는 높이(약 26px)만 박스로 잡고 나머지는 넘치게 둔다 */}
            <span className="flex h-7 w-12 items-center justify-center">
              {item.key === 'main' ? (
                <img src="/logo_icon.png" alt="" className="size-12 shrink-0" />
              ) : (
                <item.icon className={mobileActive === item.key ? 'size-5 text-white' : 'size-5 text-nav-inactive'} />
              )}
            </span>
            <span className={mobileActive === item.key ? 'text-[10px] font-semibold text-white' : 'text-[10px] font-medium text-nav-inactive'}>
              {item.label}
            </span>
            {item.key === 'mypage' && unreadCount > 0 && (
              <span className="absolute right-3 top-0 flex size-4 shrink-0 items-center justify-center rounded-full bg-white text-[9px] font-bold leading-none text-primary">
                {unreadCount > 99 ? '99+' : unreadCount}
              </span>
            )}
          </button>
        ))}
      </nav>
    </>
  )
}
