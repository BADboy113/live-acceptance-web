from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


ProjectType = Literal["single", "long_term"]
AcceptanceSection = Literal["equipment", "personnel", "unknown"]
SlotPhase = Literal["general", "start", "end"]
SlotStatus = Literal["pending", "done"]


class AcceptanceTemplateItem(BaseModel):
    line_id: str
    section: AcceptanceSection
    section_label: str
    sequence_no: int | None = None
    primary_category: str = ""
    secondary_category: str = ""
    spec_name: str = ""
    detail: str = ""
    unit: str = ""
    quantity: float | None = None
    days: int | None = None
    photo_rule: str = ""
    owner: str = ""
    source_sheet: str = ""
    source_row: int


class ManualAcceptanceItemInput(BaseModel):
    line_id: str = ""
    section: Literal["equipment", "personnel"]
    primary_category: str = ""
    secondary_category: str = ""
    spec_name: str = ""
    detail: str = ""
    unit: str = ""
    quantity: float | None = None
    days: int | None = None
    photo_rule: str = ""
    owner: str = ""


class TemplatePreview(BaseModel):
    source_filename: str
    section_counts: dict[str, int]
    item_count: int
    items: list[AcceptanceTemplateItem]
    warnings: list[str] = Field(default_factory=list)


class ProjectCreateRequest(BaseModel):
    name: str
    code: str = ""
    owner: str = ""
    project_type: ProjectType
    single_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    rest_weekdays: list[int] = Field(default_factory=list)
    excluded_dates: list[date] = Field(default_factory=list)
    notes: str = ""
    template_preview: TemplatePreview | None = None
    manual_items: list[ManualAcceptanceItemInput] = Field(default_factory=list)


class AcceptanceSlotRecord(BaseModel):
    slot_id: str
    project_item_line_id: str
    date_value: date
    phase: SlotPhase
    label: str
    status: SlotStatus = "pending"
    note: str = ""
    photo_path: str = ""
    photo_name: str = ""
    uploaded_at: datetime | None = None


class ProjectRecord(BaseModel):
    project_id: str
    name: str
    code: str = ""
    owner: str = ""
    project_type: ProjectType
    single_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    active_dates: list[date]
    rest_weekdays: list[int] = Field(default_factory=list)
    excluded_dates: list[date] = Field(default_factory=list)
    notes: str = ""
    template_source_filename: str
    item_count: int
    equipment_count: int
    personnel_count: int
    items: list[AcceptanceTemplateItem]
    excluded_item_line_ids: list[str] = Field(default_factory=list)
    slot_records: list[AcceptanceSlotRecord] = Field(default_factory=list)
    created_at: datetime


class SlotView(BaseModel):
    slot_id: str
    label: str
    phase: SlotPhase
    status: SlotStatus
    status_label: str
    photo_url: str = ""
    photo_name: str = ""
    uploaded_at_label: str = ""


class ExecutionRowView(BaseModel):
    line_id: str
    title: str
    subtitle: str = ""
    slots: list[SlotView] = Field(default_factory=list)


class DailyTaskGroup(BaseModel):
    key: str
    title: str
    item_count: int
    owner: str = ""
    photo_rule: str = ""
    items: list[AcceptanceTemplateItem]
    slots: list[SlotView] = Field(default_factory=list)
    execution_rows: list[ExecutionRowView] = Field(default_factory=list)


class ProjectDetailView(BaseModel):
    project: ProjectRecord
    date_cards: list[dict[str, str | int | bool]]
    selected_date: date
    selected_date_label: str
    total_task_count: int
    equipment_task_count: int
    personnel_task_count: int
    equipment_groups: list[DailyTaskGroup]
    personnel_groups: list[DailyTaskGroup]
