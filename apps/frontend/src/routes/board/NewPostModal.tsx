// 05_Board_새 글 작성

import { useState } from 'react'
import { createBoardPost, searchBoardSong } from '@/shared/api'
import { FirstSongField } from '@/routes/station-create/FirstSongField'
import { EMPTY_FIRST_SONG, firstSongError, firstSongUrl } from '@/routes/station-create/firstSong'

const fieldLabelClass = 'text-[13px] font-medium text-label'
const textInputClass =
  'h-10 w-full rounded-lg border border-field-border bg-field-bg px-3.5 text-base text-text placeholder:text-field-placeholder md:text-[13px]'
const errorTextClass = 'block text-xs text-danger'

const songHint = (selected: boolean) => (selected
  ? '고른 곡의 유튜브 링크가 글에 함께 올라가요.'
  : '유튜브 링크를 붙이거나, 가수와 곡 제목으로 검색해서 고를 수 있어요.')

interface NewPostModalProps {
  onClose: () => void
  onCreated: () => void
}

export function NewPostModal({ onClose, onCreated }: NewPostModalProps) {
  const [title, setTitle] = useState('')
  const [story, setStory] = useState('')
  const [song, setSong] = useState(EMPTY_FIRST_SONG)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault()
    const nextErrors: Record<string, string> = {}
    if (!title.trim()) nextErrors.title = '제목을 입력해주세요'
    if (!story.trim()) nextErrors.story = '사연을 입력해주세요'
    // 검색어만 적고 고르지 않았으면 올리지 않는다 — 검색어가 링크 자리에 들어가지 않게
    const songError = firstSongError(song, '검색한 뒤 듣고 싶은 곡의 영상을 골라주세요')
    if (songError) nextErrors.songRequestUrl = songError
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length > 0) return

    setSubmitError('')
    setIsSubmitting(true)
    try {
      await createBoardPost({
        title: title.trim(),
        body: story.trim(),
        songRequestUrl: firstSongUrl(song) ?? undefined,
      })
      onCreated()
    } catch {
      setSubmitError('글을 올리지 못했어요, 잠시 후 다시 시도해주세요')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-6">
      <form
        onSubmit={handleSubmit}
        className="flex w-full max-w-150 flex-col gap-4 rounded-xl bg-surface px-7 pb-6 pt-7 shadow-lg"
      >
        <header className="flex items-center justify-between">
          <p className="text-lg font-semibold text-text">새 글 작성</p>
          <button type="button" onClick={onClose} className="text-base text-text-muted">
            ×
          </button>
        </header>

        <p className="text-xs text-text-muted">올린 사연은 어떤 방송에서든 DJ가 읽어 줄 수 있어요.</p>

        <label className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>제목</span>
          <input
            type="text"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="예: 오늘 하루 위로가 필요해요"
            className={textInputClass}
          />
          <span className={errorTextClass}>{errors.title || ' '}</span>
        </label>

        <label className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>사연</span>
          <textarea
            value={story}
            onChange={(event) => setStory(event.target.value)}
            placeholder="오늘 있었던 이야기, 하고 싶은 말을 자유롭게 적어주세요..."
            className="h-45 w-full resize-none rounded-lg border border-field-border bg-field-bg px-3.5 py-3 text-base text-text placeholder:text-field-placeholder md:text-[13px]"
          />
          <span className={errorTextClass}>{errors.story || ' '}</span>
        </label>

        <FirstSongField
          id="board-song"
          label="🎵 듣고 싶은 곡 (선택, YouTube 링크 또는 검색어)"
          legend="검색 결과 · 듣고 싶은 곡의 영상을 골라주세요"
          hint={songHint}
          search={searchBoardSong}
          value={song}
          onChange={(next) => {
            setSong(next)
            if (errors.songRequestUrl) setErrors(({ songRequestUrl: _cleared, ...rest }) => rest)
          }}
          error={errors.songRequestUrl}
        />

        {submitError && <p className="text-xs text-danger">{submitError}</p>}

        <footer className="flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-md px-4 py-2.5 text-[13px] font-medium text-text-muted"
          >
            취소
          </button>
          <button
            type="submit"
            disabled={isSubmitting}
            className="rounded-md bg-primary px-5 py-2.5 text-[13px] font-semibold text-white disabled:opacity-60"
          >
            {isSubmitting ? '등록 중...' : '등록'}
          </button>
        </footer>
      </form>
    </div>
  )
}
