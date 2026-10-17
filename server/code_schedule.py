"""Read-only calendar preview for the shared routine scheduler."""
from datetime import datetime,timezone
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from .auth import current_user
from .code_clock import starts
from .routines import Routine,next_time

router=APIRouter(prefix='/api/code-library')


class Preview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    clock:dict|None=None
    timezone:str=Field(default='Europe/Zurich',max_length=80)
    trigger:str='interval'
    minutes:int=Field(default=1440,ge=15,le=525600)
    cron:str=Field(default='0 9 * * *',max_length=100)


@router.post('/clock-preview')
def preview(body:Preview,user=Depends(current_user)):
    try:
        ZoneInfo(body.timezone)
        now=datetime.now(timezone.utc)
        if body.clock is not None:
            dates=[datetime.fromtimestamp(t,timezone.utc) for t in starts(body.clock,now.timestamp(),zone=body.timezone)]
        else:
            routine=Routine(name='Lumen Zeitplan',trigger=body.trigger,cron=body.cron,timezone=body.timezone,interval_minutes=body.minutes)
            dates=[]
            for _ in range(3):
                now=next_time(routine.model_dump(),now);dates.append(now)
    except (ValueError,TypeError,ZoneInfoNotFoundError) as error:raise HTTPException(422,'Zeitplan oder Zeitzone ungültig.') from None
    return dict(next_runs=dates,writes=False)
