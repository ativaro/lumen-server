"""User-chosen channels share existing APNs delivery; the inbox is always durable."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, field_validator

Mode=Literal['inbox','immediate','digest']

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
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError,ValueError):
            raise ValueError('Unbekannte Zeitzone.') from None
        return value


def settings(db,user):
    row=db.execute('SELECT delivery,revision FROM notification_preferences WHERE user_id=%s FOR SHARE',(user['id'],)).fetchone()
    return Delivery(revision=row['revision'] if row else 0,**(row['delivery'] if row else {}))


def due(value:Delivery,kind,now):
    mode=value.modes.get(kind,'inbox')
    local=now.astimezone(ZoneInfo(value.timezone))
    ready=local
    if mode=='digest':
        ready=local.replace(hour=value.digest_hour,minute=0,second=0,microsecond=0)
        if ready<local:
            ready+=timedelta(days=1)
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
