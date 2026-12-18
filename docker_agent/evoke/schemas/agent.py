from __future__ import annotations

from pydantic import BaseModel


class SceneApplyReq(BaseModel):
    scene: str


class AgentCommandReq(BaseModel):
    text: str


class AgentAlertReq(BaseModel):
    title: str
    message: str
    level: str = "normal"
    source: str = "agent"
    app_name: str = "Person Evoke"
