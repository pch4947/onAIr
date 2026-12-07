// 청취 화면의 자막 메뉴 (#435) — 자막 켜기·끄기와 글자 색·배경을 방송을 들으면서 바꾼다.
// 채팅 토글처럼 고르는 즉시 적용되고, 설정 화면의 같은 항목에도 그대로 저장된다
import { useEffect, useRef, useState } from 'react'
import { ChevronRightIcon } from '@/app/icons'
import { CaptionBackgroundChoice, CaptionColorChoice } from '@/shared/CaptionChoices'
import { updateSettings, useSettings } from '@/shared/settings'

// onDark: 데스크톱은 어두운 방송 화면 위, 모바일은 밝은 바탕의 위쪽 줄에 버튼이 놓인다.
// 메뉴는 어느 쪽이든 버튼 바로 아래, 방송 화면 위에 어둡게 뜬다. 모바일은 뒤의 자막이 비치지 않게 불투명하다
export function CaptionMenu({ onDark }: { onDark: boolean }) {
  const settings = useSettings()
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  // 메뉴 밖을 누르거나 Esc를 누르면 닫는다
  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <div ref={rootRef} className="relative shrink-0">
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className={`flex items-center gap-0.5 text-[11px] font-semibold ${onDark ? 'text-white' : 'text-text'} ${
          settings.captions ? '' : 'opacity-60'}`}
      >
        자막
        <ChevronRightIcon className={`size-3 transition-transform ${open ? '-rotate-90' : 'rotate-90'}`} />
      </button>
      {open && (
        <div
          role="dialog"
          aria-label="자막 설정"
          className="absolute right-0 top-full z-30 mt-2 flex w-max flex-col gap-3 rounded-lg bg-neutral-900 p-3 text-white shadow-lg md:bg-black/85"
        >
          <button
            type="button"
            role="switch"
            aria-checked={settings.captions}
            aria-label="자막 보기"
            onClick={() => updateSettings({ captions: !settings.captions })}
            className="flex items-center justify-between gap-6 text-xs font-semibold"
          >
            자막 보기
            <span className={`relative h-4 w-7 rounded-full transition-colors ${settings.captions ? 'bg-primary' : 'bg-white/30'}`}>
              <span className={`absolute top-0.5 size-3 rounded-full bg-white shadow transition-[left] ${
                settings.captions ? 'left-3.5' : 'left-0.5'}`} />
            </span>
          </button>
          {settings.captions && (
            <>
              <div className="flex flex-col gap-1.5">
                <span className="text-[11px] text-white/70">글자 색</span>
                <CaptionColorChoice
                  tone="dark"
                  value={settings.captionColor}
                  onChange={(captionColor) => updateSettings({ captionColor })}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <span className="text-[11px] text-white/70">배경</span>
                <CaptionBackgroundChoice
                  tone="dark"
                  value={settings.captionBackground}
                  onChange={(captionBackground) => updateSettings({ captionBackground })}
                />
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}
