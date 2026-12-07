import type {
  NewsSection, Persona, PersonaFieldError, PersonaForm, SavedPersona, StationFormat, StationInfo, TalkCorner, Voice,
} from '../../shared/types'
import type { TrackCandidate } from '../listen/trackClient'

type WirePersona = Omit<Persona, 'musicTaste' | 'djName' | 'signaturePhrases'> & {
  music_taste: string[]; dj_name: string; signature_phrases: string[]
}

interface WireSavedPersona {
  id: string
  persona: WirePersona
  created_at: number
  last_used_at: number
  use_count: number
}

export interface StationResult {
  station_id: string
  status: 'preparing' | 'started' | 'rejected' | 'draining' | 'stopping' | 'cleaning' | 'ended'
  created_at: number
  hls_ready: boolean
  hls_url: string
  engine_result: { reason?: string; detail?: string } | null
  first_song_status?: 'preparing' | 'ready' | 'failed'
  config?: { format?: StationFormat; corners?: TalkCorner[] | null; persona?: { dj_name?: string } }
}

// 다중 방송(#161): 409는 진행 중인 내 방송이 있음(그 방송 ID를 함께 준다), 503 중 채널이 다 찬 경우는 따로 안내한다
const CHANNELS_BUSY = 'All channels are busy'

export class StationApiError extends Error {
  status: number
  errors: PersonaFieldError[]
  stationId?: string
  channelsBusy: boolean
  constructor(status: number, errors: PersonaFieldError[] = [], detail?: unknown) {
    const stationId = typeof detail === 'object' && detail !== null && 'station_id' in detail
      ? String((detail as { station_id: unknown }).station_id) : undefined
    const channelsBusy = status === 503 && detail === CHANNELS_BUSY
    super(status === 401 ? '로그인이 필요해요. 다시 로그인해주세요.'
      : status === 409 ? '이미 진행 중인 내 방송이 있어요. 한 사람당 방송은 하나만 열 수 있어요.'
      : status === 422 ? '입력 내용을 확인해주세요.'
      : channelsBusy ? '지금은 모든 채널에서 방송 중이에요. 잠시 후 다시 시도해주세요.'
      : '요청을 완료하지 못했어요. 잠시 후 다시 시도해주세요.')
    this.status = status
    this.errors = errors
    this.stationId = stationId
    this.channelsBusy = channelsBusy
  }
}

function toWire(persona: Persona): WirePersona {
  const { musicTaste, djName, signaturePhrases, ...rest } = persona
  return { ...rest, music_taste: musicTaste, dj_name: djName, signature_phrases: signaturePhrases }
}

function fromWire(persona: WirePersona): Persona {
  const { music_taste, dj_name, signature_phrases, ...rest } = persona
  return { ...rest, musicTaste: music_taste, djName: dj_name, signaturePhrases: signature_phrases }
}

function savedFromWire(item: WireSavedPersona): SavedPersona {
  return { id: item.id, persona: fromWire(item.persona), createdAt: item.created_at,
    lastUsedAt: item.last_used_at, useCount: item.use_count }
}

export function createStationClient(base: string, getToken: () => string | null) {
  async function request<T>(path: string, body?: unknown, key?: string, signal?: AbortSignal,
    method = body === undefined ? 'GET' : 'POST'): Promise<T> {
    const token = getToken()
    if (!token) throw new StationApiError(401)
    let response: Response
    try {
      response = await fetch(`${base}/api${path}`, {
        method,
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json',
          ...(key ? { 'Idempotency-Key': key } : {}) },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(35000)]) : AbortSignal.timeout(35000),
      })
    } catch (error) {
      if (signal?.aborted) throw error
      throw new StationApiError(503)
    }
    const payload = await response.json().catch(() => null)
    if (!response.ok) {
      // Also tolerate the older backend's detail.errors while it is being deployed.
      const errors = payload?.errors ?? payload?.detail?.errors ??
        (Array.isArray(payload?.detail) ? payload.detail.map((item: { loc: (string | number)[]; msg: string }) => ({
          field: item.loc.filter((part) => part !== 'body').join('.'), reason: item.msg,
        })) : [])
      throw new StationApiError(response.status, errors, payload?.detail)
    }
    if (response.status === 204) return undefined as T
    if (payload === null) throw new StationApiError(502)
    return payload as T
  }

  return {
    async getVoices(): Promise<Voice[]> {
      return (await request<{ voices: Voice[] }>('/voices')).voices
    },
    async generatePersonaDrafts(form: PersonaForm, count = 3): Promise<Persona[]> {
      const result = await request<{ drafts: WirePersona[] }>('/personas/drafts', { count, form: {
        ...form.style, voice: form.voice, music_taste: form.musicTaste,
        dj_name: form.djName || null, host_note: form.hostNote || null,
      } })
      return result.drafts.map(fromWire)
    },
    async checkPersonaDraft(persona: Persona): Promise<{ ok: true } | { ok: false; errors: PersonaFieldError[] }> {
      try {
        return await request<{ ok: true }>('/personas/check', { persona: toWire(persona) })
      } catch (error) {
        if (error instanceof StationApiError && error.status === 422) return { ok: false, errors: error.errors }
        throw error
      }
    },
    // 방송 만들기의 첫 노래 검색 (#346). 방송이 아직 없어 신청곡 검색(방송별)을 쓸 수 없다. 후보는 최대 3개
    async searchFirstSong(query: string, signal?: AbortSignal): Promise<TrackCandidate[]> {
      return (await request<{ candidates: TrackCandidate[] }>('/tracks/search', { query }, undefined, signal)).candidates
    },
    // presetId: 내 DJ로 시작한 방송 (#437) — 방송 전에 수정한 내용이 그 DJ에 반영된다
    async createStation(input: StationInfo & { persona: Persona; presetId?: string }, key: string): Promise<StationResult> {
      return (await request<{ station: StationResult }>('/stations', {
        persona: toWire(input.persona), broadcast_minutes: input.broadcastMinutes, topic: input.topic || null,
        ...(input.presetId ? { preset_id: input.presetId } : {}),
        ...(input.firstSongUrl ? { first_song_url: input.firstSongUrl } : {}),
        format: input.format, intensity: input.intensity,
        ...(input.format === 'talk' && input.corners ? { corners: input.corners } : {}),
        ...(input.format === 'news' && input.newsSections ? { news_sections: input.newsSections } : {}),
        ...(input.test ? { test: true } : {}),
      }, key)).station
    },
    // 내 DJ (#437) — 마지막으로 방송한 순서
    async listMyPersonas(): Promise<SavedPersona[]> {
      return (await request<{ personas: WireSavedPersona[] }>('/me/personas')).personas.map(savedFromWire)
    },
    async updateMyPersona(id: string, persona: Persona): Promise<SavedPersona> {
      return savedFromWire((await request<{ persona: WireSavedPersona }>(`/me/personas/${encodeURIComponent(id)}`,
        { persona: toWire(persona) }, undefined, undefined, 'PATCH')).persona)
    },
    async deleteMyPersona(id: string): Promise<void> {
      await request<void>(`/me/personas/${encodeURIComponent(id)}`, undefined, undefined, undefined, 'DELETE')
    },
    // 진행 중인 내 방송 (없으면 null) — 끝난 방송은 서버가 뺀다
    // test=true면 어드민의 테스트 방송 (#306). 기본은 실제 방송만
    async getMyStation(test = false): Promise<StationResult | null> {
      return (await request<{ station: StationResult | null }>(`/stations/mine${test ? '?test=true' : ''}`)).station
    },
    async getStation(id: string, signal?: AbortSignal): Promise<StationResult> {
      return (await request<{ station: StationResult }>(`/stations/${encodeURIComponent(id)}`, undefined, undefined, signal)).station
    },
    async stopStation(id: string, createdAt: number): Promise<StationResult> {
      return (await request<{ station: StationResult }>(`/stations/${encodeURIComponent(id)}/stop`,
        { created_at: createdAt })).station
    },
    // 어드민 전용. 202는 요청 접수이고, 안전 검사와 실제 전환은 엔진이 한다
    async switchPersona(id: string, persona: Persona): Promise<{ persona_id: string; dj_name: string; discarded: number }> {
      return request(`/stations/${encodeURIComponent(id)}/persona`, { persona: toWire(persona) })
    },
    // 어드민 전용. 생략한 코너·분야는 엔진 기본값을 쓴다
    async switchFormat(id: string, options: { format: StationFormat; corners?: TalkCorner[]; newsSections?: NewsSection[] }):
      Promise<{ format: StationFormat; discarded: number }> {
      return request(`/stations/${encodeURIComponent(id)}/format`, {
        format: options.format,
        ...(options.corners ? { corners: options.corners } : {}),
        ...(options.newsSections ? { news_sections: options.newsSections } : {}),
      })
    },
  }
}
