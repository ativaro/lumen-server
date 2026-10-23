"""User-chosen channels share existing APNs delivery; the inbox is always durable."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .notifications import authorize

router=APIRouter(prefix='/api/notifications/delivery')
Mode=Literal['inbox','immediate','digest']
KINDS=('result','question','decision','suggestion','problem','message','reminder')

class Delivery(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0,strict=True)
    modes:dict[Literal['result','question','decision','suggestion','problem','message','reminder'],Mode]=Field(default_factory=dict)
    timezone:str=Field(default='UTC',max_length=100)
    quiet_from:int=Field(default=22,ge=0,le=23,strict=True)
    quiet_until:int=Field(default=8,ge=0,le=23,strict=True)
    digest_hour:int=Field(default=9,ge=0,le=23,strict=True)

    @field_validator('timezone')
    @classmethod
    def zone(cls,value):
        try:ZoneInfo(value)
        except (ZoneInfoNotFoundError,ValueError):raise ValueError('Unbekannte Zeitzone.') from None
        return value


def settings(db,user):
    row=db.execute('SELECT delivery,revision FROM notification_preferences WHERE user_id=%s FOR SHARE',(user['id'],)).fetchone()
    return Delivery(revision=row['revision'] if row else 0,**(row['delivery'] if row else {}))


@router.get('')
def get(user=Depends(current_user)):
    authorize(user)
    with connection(user['id']) as db:
        value=settings(db,user)
        legacy=db.execute('SELECT proactive_push FROM notification_preferences WHERE user_id=%s',(user['id'],)).fetchone()
        if legacy and legacy['proactive_push'] and 'suggestion' not in value.modes:
            value=value.model_copy(update={'modes':{**value.modes,'suggestion':'immediate'}})
        return value


@router.put('')
def put(body:Delivery,user=Depends(current_user)):
    authorize(user)
    value=body.model_dump(exclude={'revision'})
    with connection(user['id']) as db:
        if body.revision==0:
            row=db.execute('INSERT INTO notification_preferences(user_id,delivery,proactive_push) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING revision',(user['id'],Jsonb(value),body.modes.get('suggestion','inbox')!='inbox')).fetchone()
        else:
            row=db.execute('UPDATE notification_preferences SET delivery=%s,proactive_push=CASE WHEN %s THEN %s ELSE proactive_push END,revision=revision+1 WHERE user_id=%s AND revision=%s RETURNING revision',(Jsonb(value),'suggestion' in body.modes,body.modes.get('suggestion','inbox')!='inbox',user['id'],body.revision)).fetchone()
        if not row:raise HTTPException(409,'Die Zustellung wurde inzwischen geändert. Bitte neu laden.')
        legacy=db.execute('SELECT proactive_push FROM notification_preferences WHERE user_id=%s',(user['id'],)).fetchone()['proactive_push']
        after=0
        while True:
            rows=db.execute('SELECT id,kind,proactive,visible_after,snoozed_until FROM notifications WHERE user_id=%s AND push_pending AND id>%s ORDER BY id LIMIT 500 FOR UPDATE',(user['id'],after)).fetchall()
            if not rows:break
            for pending in rows:
                prefs=body
                if pending['proactive'] and 'suggestion' not in body.modes:
                    prefs=body.model_copy(update={'modes':{**body.modes,'suggestion':'immediate' if legacy else 'inbox'}})
                ready=max(datetime.now(timezone.utc),pending['visible_after'],pending['snoozed_until'] or pending['visible_after'])
                mode,ready=due(prefs,pending['kind'],ready)
                db.execute('UPDATE notifications SET push_pending=%s,push_after=%s,push_mode=%s WHERE id=%s',(mode!='inbox',ready,'digest' if mode=='digest' else 'immediate',pending['id']))
            after=rows[-1]['id']
        return {**value,'revision':row['revision']}


def due(value:Delivery,kind,now):
    mode=value.modes.get(kind,'inbox')
    local=now.astimezone(ZoneInfo(value.timezone))
    ready=local
    if mode=='digest':
        ready=local.replace(hour=value.digest_hour,minute=0,second=0,microsecond=0)
        if ready<local:ready+=timedelta(days=1)
    start,end=value.quiet_from,value.quiet_until
    quiet=start!=end and ((start<=ready.hour<end) if start<end else (ready.hour>=start or ready.hour<end))
    if quiet:
        day=ready+timedelta(days=1) if start>end and ready.hour>=start else ready
        ready=day.replace(hour=end,minute=0,second=0,microsecond=0)
    return mode,ready.astimezone(timezone.utc)


def schedule(db,user_id,identity,kind,visible_after,prefs=None):
    prefs=prefs or settings(db,{'id':user_id})
    mode,ready=due(prefs,kind,max(datetime.now(timezone.utc),visible_after))
    db.execute('UPDATE notifications SET push_pending=%s,push_after=%s,push_mode=%s WHERE id=%s',
               (mode!='inbox',ready,'digest' if mode=='digest' else 'immediate',identity))
