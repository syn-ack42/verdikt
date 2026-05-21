from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends

from verdikt.api.deps import AuthenticatedUser, get_current_user
from verdikt.llm_activity import bus

router = APIRouter(prefix="/api/llm-activity", tags=["llm-activity"])


@router.get("")
async def get_activity(user: Annotated[AuthenticatedUser, Depends(get_current_user)]):
    return {"events": [asdict(e) for e in reversed(bus.get_events(user.id))]}


@router.delete("")
async def clear_activity(user: Annotated[AuthenticatedUser, Depends(get_current_user)]):
    bus.clear(user.id)
    return {"ok": True}
