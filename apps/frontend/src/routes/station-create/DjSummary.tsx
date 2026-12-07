// 내 DJ (#437) 한 칸의 요약 — 방송 만들기의 DJ 고르기와 마이페이지 "내 DJ"가 같이 쓴다

import { curatedVoiceLabel } from '@/routes/station-create/voiceOptions'
import { styleTags } from '@/shared/personaLabels'
import type { SavedPersona } from '@/shared/types'

export function DjSummary({ dj }: { dj: SavedPersona }) {
  // 추천 목록 밖의 목소리는 영어 이름뿐이라 보이지 않는다 (voiceOptions.curatedVoiceLabel)
  const voice = curatedVoiceLabel(dj.persona.voice)
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="flex flex-wrap items-center gap-2">
        <span className="text-base font-semibold text-text">{dj.persona.djName}</span>
        {/* 청취 화면 DJ 정보 창(DjInfoModal)의 꼬리표와 같은 모양 */}
        <span className="whitespace-nowrap rounded-xl bg-primary-soft px-2 py-0.5 text-[11px] font-semibold text-primary">
          {dj.useCount}번 방송
        </span>
      </p>
      <p className="text-xs text-text-muted">{dj.persona.concept}</p>
      <p className="text-[11px] text-label">{[...styleTags(dj.persona.style), voice].filter(Boolean).join(' · ')}</p>
    </div>
  )
}
