from __future__ import annotations

from collections import OrderedDict
from datetime import date

from .display_text import clean_display_text
from .models import (
    AcceptanceTemplateItem,
    DailyTaskGroup,
    ExecutionRowView,
    ProjectDetailView,
    ProjectRecord,
    SlotView,
)


WEEKDAY_LABELS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def active_project_items(project: ProjectRecord) -> list[AcceptanceTemplateItem]:
    excluded = set(project.excluded_item_line_ids)
    return [item for item in project.items if item.line_id not in excluded]


def build_project_detail_view(project: ProjectRecord, selected_date: date | None = None) -> ProjectDetailView:
    if not project.active_dates:
        raise ValueError("项目没有可执行日期。")

    effective_date = selected_date or project.active_dates[0]
    if effective_date not in project.active_dates:
        effective_date = project.active_dates[0]

    selected_slots = {
        (slot.project_item_line_id, slot.phase): slot
        for slot in project.slot_records
        if slot.date_value == effective_date
    }
    active_items = active_project_items(project)
    equipment_items = [item for item in active_items if item.section == "equipment"]
    personnel_items = [item for item in active_items if item.section == "personnel"]

    return ProjectDetailView(
        project=project,
        date_cards=_build_date_cards(project.active_dates, effective_date),
        selected_date=effective_date,
        selected_date_label=_format_date_label(effective_date),
        total_task_count=len(active_items),
        equipment_task_count=len(equipment_items),
        personnel_task_count=len(personnel_items),
        equipment_groups=_build_group_views(equipment_items, selected_slots, include_attendance_pair=False),
        personnel_groups=_build_group_views(personnel_items, selected_slots, include_attendance_pair=True),
    )


def _build_date_cards(active_dates: list[date], selected_date: date) -> list[dict[str, str | int | bool]]:
    return [
        {
            "index": index,
            "value": value.isoformat(),
            "label": value.strftime("%m-%d"),
            "weekday": WEEKDAY_LABELS[value.weekday()],
            "active": value == selected_date,
        }
        for index, value in enumerate(active_dates, start=1)
    ]


def _build_group_views(
    items: list[AcceptanceTemplateItem],
    selected_slots: dict[tuple[str, str], object],
    *,
    include_attendance_pair: bool,
) -> list[DailyTaskGroup]:
    grouped: OrderedDict[str, list[AcceptanceTemplateItem]] = OrderedDict()
    for item in items:
        group_key = " / ".join(
            filter(
                None,
                [
                    clean_display_text(item.primary_category),
                    clean_display_text(item.secondary_category),
                    clean_display_text(item.spec_name),
                ],
            )
        ) or item.line_id
        grouped.setdefault(group_key, []).append(item)

    result: list[DailyTaskGroup] = []
    for key, grouped_items in grouped.items():
        owners = [item.owner for item in grouped_items if item.owner]
        rules = [item.photo_rule for item in grouped_items if item.photo_rule]
        execution_rows = [
            _build_execution_row(item, selected_slots, include_attendance_pair=include_attendance_pair)
            for item in grouped_items
        ]
        result.append(
            DailyTaskGroup(
                key=key,
                title=key,
                item_count=len(grouped_items),
                owner=" / ".join(_dedupe(owners)),
                photo_rule=" / ".join(_dedupe(rules)),
                items=grouped_items,
                slots=[],
                execution_rows=execution_rows,
            )
        )
    return result


def _build_execution_row(
    item: AcceptanceTemplateItem,
    selected_slots: dict[tuple[str, str], object],
    *,
    include_attendance_pair: bool,
) -> ExecutionRowView:
    if include_attendance_pair:
        slots = [
            _build_slot_view(selected_slots.get((item.line_id, "start"))),
            _build_slot_view(selected_slots.get((item.line_id, "end"))),
        ]
    else:
        slots = [_build_slot_view(selected_slots.get((item.line_id, "general")))]

    return ExecutionRowView(
        line_id=item.line_id,
        title=clean_display_text(item.detail or item.spec_name or item.secondary_category or item.primary_category or item.line_id),
        subtitle=clean_display_text(item.spec_name or item.secondary_category or item.primary_category or ""),
        slots=[slot for slot in slots if slot is not None],
    )


def _format_date_label(value: date) -> str:
    return f"{value.isoformat()} {WEEKDAY_LABELS[value.weekday()]}"


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _build_slot_view(slot) -> SlotView | None:
    if slot is None:
        return None
    return SlotView(
        slot_id=slot.slot_id,
        label=clean_display_text(slot.label),
        phase=slot.phase,
        status=slot.status,
        status_label="已拍" if slot.status == "done" else "待拍",
        photo_url=f"/runtime/uploads/{_runtime_photo_suffix(slot.photo_path)}" if slot.photo_path else "",
        photo_name=slot.photo_name,
        uploaded_at_label=slot.uploaded_at.strftime("%m-%d %H:%M") if slot.uploaded_at else "",
    )


def _runtime_photo_suffix(photo_path: str) -> str:
    marker = "runtime\\uploads\\"
    normalized = photo_path.replace("/", "\\")
    if marker in normalized:
        return normalized.split(marker, 1)[1].replace("\\", "/")
    return ""
