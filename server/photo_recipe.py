from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal


class MaskMark(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    x: float = Field(ge=0, le=100)
    y: float = Field(ge=0, le=100)
    radius: float = Field(ge=0.1, le=10)
    visible: bool


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    rotation: int = Field(default=0, ge=0, le=3)
    x: float = Field(default=0, ge=0, lt=100)
    y: float = Field(default=0, ge=0, lt=100)
    width: float = Field(default=100, gt=0, le=100)
    height: float = Field(default=100, gt=0, le=100)
    brightness: float = Field(default=0, ge=-50, le=50)
    contrast: float = Field(default=0, ge=-50, le=50)
    saturation: float = Field(default=0, ge=-100, le=100)
    flip_horizontal: bool = False
    warmth: float = Field(default=0, ge=-50, le=50)
    straighten: float = Field(default=0, ge=-15, le=15)
    operation: Literal["basic", "cutout", "upscale", "restore", "mask"] = "basic"
    marks: list[MaskMark] = Field(default_factory=list, max_length=1000)
    scale: Literal[2, 4] = 2
    strength: float = Field(default=0.5, ge=0, le=1)

    @model_validator(mode="after")
    def crop(self):
        if self.x + self.width > 100 or self.y + self.height > 100:
            raise ValueError("Der Ausschnitt liegt außerhalb des Bildes.")
        if self.operation != "basic" and (
            self.rotation
            or self.x
            or self.y
            or self.width != 100
            or self.height != 100
            or self.brightness
            or self.contrast
            or self.saturation
            or self.flip_horizontal
            or self.warmth
            or self.straighten
        ):
            raise ValueError("KI-Bearbeitung und Bildkorrekturen bitte als getrennte Varianten speichern.")
        if bool(self.marks) != (self.operation == "mask"):
            raise ValueError("Maskenkorrektur benötigt Pinselmarkierungen.")
        return self

    def stored(self):
        data = self.model_dump()
        for key in ("flip_horizontal", "warmth", "straighten"):
            if not data[key]:
                data.pop(key)  # Preserve existing recipes and idempotency hashes at zero defaults.
        if not self.marks:
            data.pop("marks")
        if self.operation == "basic":
            for key in ("operation", "scale", "strength"):
                data.pop(key)
        return data
