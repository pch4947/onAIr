"""내 DJ (#437) — 방송에 썼던 DJ(persona)를 계정별로 기억해 다시 고르고, 마이페이지에서 보고 수정하고 지운다.

방송을 만들 때 쓴 DJ를 자동으로 저장한다. 같은 DJ(저장한 DJ로 시작했거나 내용이 똑같은 DJ)를 다시 쓰면 새로 쌓지 않고
마지막 사용 시각과 횟수만 바꾼다. 계정당 MAX_SAVED개까지 두고, 넘으면 가장 오래 안 쓴 DJ부터 지운다.
게스트의 DJ는 게스트 계정이 끝나는 시각에 함께 사라진다.
"""
import asyncio
import json
import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from onair_schema import Persona
from pydantic import BaseModel, ConfigDict
from redis.exceptions import RedisError

from .auth import get_current_user

router = APIRouter(prefix='/api/me/personas')
User = Annotated[dict, Depends(get_current_user)]

MAX_SAVED = 20  # [임시값] 계정당 저장하는 DJ 수
PRESET_ID = r'^dj_[0-9a-f]{32}$'
PresetId = Annotated[str, Path(pattern=PRESET_ID)]


def personas_key(user_id: str) -> str:
    return f'backend:user-personas:{user_id}'


def persona_body(persona: Persona) -> dict:
    """저장하는 DJ 본문. persona_id는 방송마다 새로 발급되므로 빼고 둔다."""
    return persona.model_dump(exclude={'persona_id'})


def public(item: dict) -> dict:
    return {key: item[key] for key in ('id', 'persona', 'created_at', 'last_used_at', 'use_count')}


class PersonaShelf:
    """사용자별 Redis 해시 하나(DJ ID → 기록 JSON). 읽고 고쳐 쓰는 동안은 잠금 하나로 막는다 —
    방송 생성 잠금(creation_lock)처럼 백엔드 프로세스가 하나라는 전제다."""

    def __init__(self, redis, lock: asyncio.Lock | None = None):
        self.redis = redis
        self.lock = lock or asyncio.Lock()

    async def _items(self, user_id: str) -> dict[str, dict]:
        return {key: json.loads(raw) for key, raw in (await self.redis.hgetall(personas_key(user_id))).items()}

    async def list(self, user_id: str) -> list[dict]:
        return sorted((await self._items(user_id)).values(), key=lambda item: item['last_used_at'], reverse=True)

    async def remember(self, user: dict, persona: Persona, preset_id: str | None, generation: str) -> str:
        """방송을 만들 때 쓴 DJ를 기록하고 그 DJ의 ID를 돌려준다. 같은 방송(generation)을 다시 알려도 한 번만 센다."""
        body = persona_body(persona)
        key = personas_key(user['id'])
        async with self.lock:
            items = await self._items(user['id'])
            replayed = next((item for item in items.values() if item.get('generation') == generation), None)
            if replayed:
                return replayed['id']
            target = items.get(preset_id) if preset_id else None
            target = target or next((item for item in items.values() if item['persona'] == body), None)
            now = time.time()
            if target:
                target |= dict(persona=body, last_used_at=now, use_count=target['use_count'] + 1, generation=generation)
            else:
                target = dict(id='dj_' + uuid4().hex, persona=body, created_at=now, last_used_at=now,
                              use_count=1, generation=generation)
            items[target['id']] = target
            # 방금 쓴 DJ는 가장 최근이라 지우는 쪽에 들어가지 않는다
            evicted = sorted(items.values(), key=lambda item: item['last_used_at'])[:max(0, len(items) - MAX_SAVED)]
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.hset(key, target['id'], json.dumps(target, ensure_ascii=False))
                if evicted:
                    pipe.hdel(key, *(item['id'] for item in evicted))
                if user.get('kind') == 'guest' and user.get('expiresAt'):
                    pipe.expireat(key, int(user['expiresAt']) + 1)
                await pipe.execute()
            return target['id']

    async def update(self, user_id: str, preset_id: str, persona: Persona) -> dict | None:
        """내용만 바꾼다. 마지막 사용 시각과 횟수는 방송할 때만 바뀐다."""
        key = personas_key(user_id)
        async with self.lock:
            raw = await self.redis.hget(key, preset_id)
            if raw is None:
                return None
            item = json.loads(raw) | {'persona': persona_body(persona)}
            await self.redis.hset(key, preset_id, json.dumps(item, ensure_ascii=False))
            return item

    async def delete(self, user_id: str, preset_id: str) -> bool:
        async with self.lock:
            return bool(await self.redis.hdel(personas_key(user_id), preset_id))


def shelf(request: Request) -> PersonaShelf:
    state = request.app.state
    lock = getattr(state, 'persona_lock', None)
    if lock is None:
        lock = state.persona_lock = asyncio.Lock()
    return PersonaShelf(state.redis, lock)


class PersonaEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    persona: Persona


@router.get('')
async def my_personas(request: Request, response: Response, user: User):
    """내가 방송에 썼던 DJ — 마지막으로 쓴 순서."""
    response.headers['Cache-Control'] = 'no-store'
    try:
        async with asyncio.timeout(3):
            items = await shelf(request).list(user['id'])
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    return {'personas': [public(item) for item in items]}


@router.patch('/{preset_id}')
async def edit_persona(preset_id: PresetId, body: PersonaEdit, request: Request, user: User):
    """저장한 DJ를 수정한다. 방송 만들기처럼 스키마만 검사하고, 엔진 검사는 화면이 저장 전에 한다."""
    if body.persona.persona_id is not None:
        raise HTTPException(422, 'Submit the persona without persona_id')
    try:
        async with asyncio.timeout(3):
            item = await shelf(request).update(user['id'], preset_id, body.persona)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    if item is None:
        raise HTTPException(404, 'DJ not found')
    return {'persona': public(item)}


@router.delete('/{preset_id}', status_code=204)
async def delete_persona(preset_id: PresetId, request: Request, user: User):
    try:
        async with asyncio.timeout(3):
            deleted = await shelf(request).delete(user['id'], preset_id)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    if not deleted:
        raise HTTPException(404, 'DJ not found')
    return Response(status_code=204)
