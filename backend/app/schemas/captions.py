from pydantic import BaseModel, Field


class CaptionSegmentOut(BaseModel):
    start_ms: int
    end_ms: int
    text: str


class CaptionsOut(BaseModel):
    status: str
    segments: list[CaptionSegmentOut]


class CaptionSegmentIn(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    text: str = Field(min_length=1)


class CaptionsEditIn(BaseModel):
    segments: list[CaptionSegmentIn]
