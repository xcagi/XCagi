"""合同生命周期 + 电子签 API 请求体。"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class ContractTransitionBody(BaseModel):
    market_user_id: int
    status: str = Field(..., min_length=1)
    username: str = ""
    note: str = ""

    @field_validator("status")
    @classmethod
    def manual_status(cls, value: str) -> str:
        if value.strip().casefold() == "signed":
            raise ValueError("已签状态需要原签署任务确认")
        return value


class EsignStartBody(BaseModel):
    market_user_id: int
    party_a: str = Field(..., min_length=1)
    username: str = ""
    party_b: str = ""


class EsignSignCompleteBody(BaseModel):
    token: str = Field(..., min_length=1)
    agree: bool = False
    signer_name: str = ""
