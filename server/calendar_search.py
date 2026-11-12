"""Search and free intervals from the same permission-checked occurrence reader."""

from datetime import date, time
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator




class CalendarRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calendars: list[UUID] = Field(min_length=1, max_length=50)
    start: date
    end: date
    timezone: str = Field(default="UTC", max_length=100)

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.calendars)) != len(self.calendars) or not 0 < (self.end - self.start).days <= 366:
            raise ValueError("Kalender einmal und einen Zeitraum bis zu einem Jahr wählen.")
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Ungültige Zeitzone.") from None
        return self


class Search(CalendarRange):
    query: str = Field(default="", max_length=200)
    offset: int = Field(default=0, ge=0, le=20000)


class Availability(CalendarRange):
    duration: int = Field(default=30, ge=1, le=1440)
    start_time: time = time(9)
    end_time: time = time(17)
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4], min_length=1, max_length=7
    )

    @model_validator(mode="after")
    def window(self):
        if (
            self.start_time.tzinfo
            or self.end_time.tzinfo
            or self.start_time >= self.end_time
            or (self.end - self.start).days > 31
            or len(set(self.weekdays)) != len(self.weekdays)
        ):
            raise ValueError("Tagesbeginn vor Ende, Wochentage einmal und höchstens31 Tage wählen.")
        return self
