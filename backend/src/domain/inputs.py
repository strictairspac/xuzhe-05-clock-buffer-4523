from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: Code
    generation: int = Field(default=0, ge=0, le=1_000_000)
    read_ms: int = Field(ge=1, le=10_000)
    write_ms: int = Field(ge=1, le=10_000)


class PageEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    op: Literal["read", "write", "pin", "unpin"]
    code: Code


class FlushEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    op: Literal["flush"]


Event = Annotated[PageEvent | FlushEvent, Field(union_mode="left_to_right")]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    frames: int = Field(ge=1, le=64)
    pages: list[Page] = Field(min_length=1, max_length=512)
    events: list[Event] = Field(min_length=1, max_length=512)

    @model_validator(mode="after")
    def known_pages(self):
        codes = {page.code for page in self.pages}
        if len(codes) != len(self.pages):
            raise ValueError("切片编号必须唯一")
        for event in self.events:
            if isinstance(event, PageEvent) and event.code not in codes:
                raise ValueError(f"未知切片编号 {event.code}")
        return self
