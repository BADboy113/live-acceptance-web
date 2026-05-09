from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from .models import AcceptanceSlotRecord, ProjectCreateRequest, ProjectRecord


class ProjectStorage:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.data_path = self.root / "projects.json"

    def list_projects(self) -> list[ProjectRecord]:
        if not self.data_path.exists():
            return []
        payload = json.loads(self.data_path.read_text(encoding="utf-8"))
        projects = [ProjectRecord.model_validate(item) for item in payload]
        return [ensure_project_slots(project) for project in projects]

    def save_projects(self, projects: list[ProjectRecord]) -> None:
        self.data_path.write_text(
            json.dumps(
                [project.model_dump(mode="json") for project in projects],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def create_project(self, project: ProjectRecord) -> None:
        projects = self.list_projects()
        projects.insert(0, project)
        self.save_projects(projects)

    def get_project(self, project_id: str) -> ProjectRecord | None:
        for project in self.list_projects():
            if project.project_id == project_id:
                return project
        return None

    def update_project(self, project: ProjectRecord) -> None:
        projects = self.list_projects()
        updated: list[ProjectRecord] = []
        replaced = False
        for current in projects:
            if current.project_id == project.project_id:
                updated.append(project)
                replaced = True
            else:
                updated.append(current)
        if not replaced:
            raise ValueError("没有找到需要更新的项目。")
        self.save_projects(updated)

    def delete_project(self, project_id: str) -> None:
        projects = self.list_projects()
        remaining = [project for project in projects if project.project_id != project_id]
        if len(remaining) == len(projects):
            raise ValueError("没有找到需要删除的项目。")
        self.save_projects(remaining)


def compute_active_dates(payload: ProjectCreateRequest) -> list[date]:
    if payload.project_type == "single":
        if payload.single_date is None:
            raise ValueError("单次项目必须指定执行日期。")
        return [payload.single_date]

    if payload.start_date is None or payload.end_date is None:
        raise ValueError("长期项目必须填写开始日期和结束日期。")
    if payload.end_date < payload.start_date:
        raise ValueError("结束日期不能早于开始日期。")

    excluded = set(payload.excluded_dates)
    active_dates: list[date] = []
    cursor = payload.start_date
    while cursor <= payload.end_date:
        if cursor.weekday() not in payload.rest_weekdays and cursor not in excluded:
            active_dates.append(cursor)
        cursor = cursor.fromordinal(cursor.toordinal() + 1)

    if not active_dates:
        raise ValueError("按当前日期范围和休息日设置，没有可执行的验收日期。")

    return active_dates


def compute_active_dates_for_project(project: ProjectRecord) -> list[date]:
    if project.project_type == "single":
        target_date = project.single_date or (project.active_dates[0] if project.active_dates else None)
        if target_date is None:
            raise ValueError("单次项目缺少执行日期。")
        if target_date in set(project.excluded_dates):
            raise ValueError("当前单次项目已被标记为休息日，没有可执行日期。")
        return [target_date]

    start_date = project.start_date or _safe_min(project.active_dates)
    end_date = project.end_date or _safe_max(project.active_dates)
    if start_date is None or end_date is None:
        raise ValueError("长期项目缺少起止日期，无法重新计算。")

    excluded = set(project.excluded_dates)
    active_dates: list[date] = []
    cursor = start_date
    while cursor <= end_date:
        if cursor.weekday() not in project.rest_weekdays and cursor not in excluded:
            active_dates.append(cursor)
        cursor = cursor.fromordinal(cursor.toordinal() + 1)

    if not active_dates:
        raise ValueError("当前休息日设置会导致项目没有可执行日期。")
    return active_dates


def _safe_min(values: list[date]) -> date | None:
    return min(values) if values else None


def _safe_max(values: list[date]) -> date | None:
    return max(values) if values else None


def ensure_project_slots(project: ProjectRecord) -> ProjectRecord:
    project.slot_records = reconcile_project_slots(project)
    return project


def reconcile_project_slots(
    project: ProjectRecord,
    existing_slots: list[AcceptanceSlotRecord] | None = None,
) -> list[AcceptanceSlotRecord]:
    desired = build_default_slots(project)
    existing = {slot.slot_id: slot for slot in (existing_slots if existing_slots is not None else project.slot_records)}
    merged: list[AcceptanceSlotRecord] = []
    for slot in desired:
        current = existing.get(slot.slot_id)
        if current is None:
            merged.append(slot)
            continue
        merged.append(
            slot.model_copy(
                update={
                    "status": current.status,
                    "note": current.note,
                    "photo_path": current.photo_path,
                    "photo_name": current.photo_name,
                    "uploaded_at": current.uploaded_at,
                }
            )
        )
    return merged


def restore_project_media(project: ProjectRecord, uploads_root: Path) -> ProjectRecord:
    changed = False
    for slot in project.slot_records:
        if slot.photo_path and Path(slot.photo_path).exists():
            continue

        slot_dir = uploads_root / project.project_id / slot.date_value.isoformat() / slot.slot_id
        if not slot_dir.exists():
            continue

        candidates = sorted(path for path in slot_dir.iterdir() if path.is_file())
        if not candidates:
            continue

        photo_file = candidates[0]
        stat = photo_file.stat()
        slot.photo_path = str(photo_file)
        if not slot.photo_name:
            slot.photo_name = photo_file.name
        slot.uploaded_at = slot.uploaded_at or datetime.fromtimestamp(stat.st_mtime)
        changed = True

        if slot.status != "done":
            slot.status = "done"

    if changed:
        for slot in project.slot_records:
            if slot.photo_path and slot.status != "done":
                slot.status = "done"
    return project


def build_default_slots(project: ProjectRecord) -> list[AcceptanceSlotRecord]:
    slots: list[AcceptanceSlotRecord] = []
    active_line_ids = {
        item.line_id
        for item in project.items
        if item.line_id not in set(project.excluded_item_line_ids)
    }
    for date_value in project.active_dates:
        for item in project.items:
            if item.line_id not in active_line_ids:
                continue
            phases = ["general"] if item.section == "equipment" else ["start", "end"]
            for phase in phases:
                label = _build_slot_label(item, phase)
                slots.append(
                    AcceptanceSlotRecord(
                        slot_id=f"{item.line_id}__{date_value.isoformat()}__{phase}",
                        project_item_line_id=item.line_id,
                        date_value=date_value,
                        phase=phase,
                        label=label,
                    )
                )
    return slots


def _build_slot_label(item, phase: str) -> str:
    base = item.detail or item.spec_name or item.secondary_category or item.primary_category or item.line_id
    if phase == "start":
        return f"上班 - {base}"
    if phase == "end":
        return f"下班 - {base}"
    return base
