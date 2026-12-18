from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class GoalReq(BaseModel):
    kind: str = "monthly"  # long_term | yearly | monthly | experiment_30m
    title: str
    description: str = ""
    worst_case_warning: str = ""
    parent_id: Optional[int] = None
    status: str = "active"  # active | paused | completed | archived
    target_date: str = ""
    progress_pct: int = 0
    meta: Dict[str, Any] = Field(default_factory=dict)


class ProjectLogReq(BaseModel):
    progress_type: str = "internal_build"  # study_prep | internal_build | public_release
    title: str
    detail: str = ""
    release_url: str = ""
    log_date: str = ""


class ProjectFeedbackReq(BaseModel):
    external_feedback: str


class OneDayWizardReq(BaseModel):
    long_term_goal: str
    worst_case_warning: str = ""
    yearly_project: str = ""
    monthly_project: str = ""
    experiment_30m: str = ""
    first_step_8m: str = ""
