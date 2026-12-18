from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class DailyReviewSaveReq(BaseModel):
    summary_md: str = ""
    health_analysis: str = ""
    learning_analysis: str = ""
    output_analysis: str = ""
    suggestions: List[str] = Field(default_factory=list)
    qa: List[Dict[str, Any]] = Field(default_factory=list)
    next_first_step: str = ""
    next_core_task: str = ""
    day_mode: str = "normal"  # normal | recovery
    source: str = "manual"  # manual | ai_mcp


class ApplyPlanTaskItem(BaseModel):
    task_id: Optional[int] = None
    title: str
    subject: str = "核心任务"
    planned_minutes: int = 45
    priority_tier: str = "core"  # core | secondary | normal
    task_kind: str = "build"  # build | study | general
    first_step_8m: str = ""
    project_id: Optional[int] = None
    scheduled_date: str = ""
    is_recovery: bool = False
    status: str = "pending"


class ApplyPlanNoteItem(BaseModel):
    title: str
    content: str = ""
    tags: List[str] = Field(default_factory=list)
    source: str = "review"


class ApplyPlanReq(BaseModel):
    date: str = ""
    tasks: List[ApplyPlanTaskItem] = Field(default_factory=list)
    postpone_task_ids: List[int] = Field(default_factory=list)
    recovery_mode: Optional[bool] = None
    next_first_step: Optional[str] = None
    next_core_task: Optional[str] = None
    bedtime_alarm: Optional[str] = None
    notes: List[ApplyPlanNoteItem] = Field(default_factory=list)


class NoteReq(BaseModel):
    title: str
    content: str = ""
    tags: List[str] = Field(default_factory=list)
    source: str = "manual"  # manual | review | external_ai
    review_date: str = ""
    pinned: bool = False


class NoteConvertReq(BaseModel):
    kind: str = "monthly"  # monthly | experiment_30m | yearly


class DistractionChoiceReq(BaseModel):
    choice: str  # stuck | tired | research
    app_or_domain: str = ""
    note: str = ""
    intervention_id: Optional[int] = None


class MicroStartReq(BaseModel):
    task_id: Optional[int] = None
    title: str = ""
    first_step: str = ""
    minutes: int = 8
    enable_dnd: bool = True


class RecoveryAcceptReq(BaseModel):
    postpone_heavy: bool = True
    bedtime_alarm: str = ""


class WorkbenchModeReq(BaseModel):
    mode: str  # normal | recovery
    date: str = ""


class FocusExperimentReq(BaseModel):
    metric: Literal["bed_social", "longest"]
    action: Literal["start", "stop"]
