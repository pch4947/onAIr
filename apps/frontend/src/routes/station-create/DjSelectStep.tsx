// 방송 만들기 — 형식 다음에 새 DJ를 만들지, 전에 함께한 DJ(#437)로 할지 고른다

import { DjSummary } from '@/routes/station-create/DjSummary'
import type { SavedPersona } from '@/shared/types'

interface DjSelectStepProps {
  djs: SavedPersona[]
  isLoading: boolean
  onBack: () => void
  onNew: () => void
  onSelect: (dj: SavedPersona) => void
}

export function DjSelectStep({ djs, isLoading, onBack, onNew, onSelect }: DjSelectStepProps) {
  return (
    <div className="flex w-full flex-col gap-5">
      <div className="flex flex-col gap-1">
        <button type="button" onClick={onBack} className="self-start text-xs text-text-muted">
          ← 형식 다시 고르기
        </button>
        <h1 className="text-[22px] font-semibold text-text">어떤 DJ와 방송할까요?</h1>
        <p className="text-[13px] text-text-muted">전에 함께한 DJ를 고르면 캐릭터를 새로 만들지 않아도 돼요</p>
      </div>

      <button
        type="button"
        onClick={onNew}
        className="flex flex-col gap-1 rounded-lg border border-dashed border-field-border px-4 py-3 text-left"
      >
        <span className="text-sm font-semibold text-text">+ 새 DJ 만들기</span>
        <span className="text-xs text-text-muted">스타일을 고르면 AI가 캐릭터 초안을 만들어드려요</span>
      </button>

      <section aria-labelledby="dj-select-saved" className="flex flex-col gap-2">
        <h2 id="dj-select-saved" className="text-[13px] font-medium text-label">내 DJ</h2>
        {isLoading ? (
          <p className="text-xs text-text-muted">불러오는 중...</p>
        ) : djs.length === 0 ? (
          <p className="text-xs text-text-muted">아직 함께 방송한 DJ가 없어요</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {djs.map((dj) => (
              <li key={dj.id}>
                <button
                  type="button"
                  onClick={() => onSelect(dj)}
                  className="w-full rounded-lg border border-field-border bg-field-bg px-4 py-3 text-left hover:border-primary"
                >
                  <DjSummary dj={dj} />
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
