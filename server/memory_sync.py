"""Opt-in, private-account memory replication; synchronization grants no AI consent."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["fact", "preference", "decision", "solution"] = "fact"
    scope: Literal["global"] = "global"
    source: str = Field(default="", max_length=2000)
    evidence: str = Field(default="", max_length=500)
    automatic: bool = False
    correction: bool = False
    verification: Literal["", "user"] = ""
