from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Iterable

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from .display_text import clean_display_text
from .models import AcceptanceTemplateItem, TemplatePreview


SECTION_MAP = {
    "设备类验收": ("equipment", "设备类验收"),
    "人员类验收": ("personnel", "人员类验收"),
}


def parse_acceptance_template(*, filename: str, content: bytes) -> TemplatePreview:
    workbook = load_workbook(BytesIO(content), data_only=True)
    items: list[AcceptanceTemplateItem] = []
    warnings: list[str] = []

    for sheet in workbook.worksheets:
        items.extend(_parse_sheet(sheet))

    if not items:
        warnings.append("没有识别到有效的验收项，请确认导入的是验收模板表。")

    section_counts = {
        "equipment": sum(1 for item in items if item.section == "equipment"),
        "personnel": sum(1 for item in items if item.section == "personnel"),
        "unknown": sum(1 for item in items if item.section == "unknown"),
    }

    return TemplatePreview(
        source_filename=Path(filename).name,
        section_counts=section_counts,
        item_count=len(items),
        items=items,
        warnings=warnings,
    )


def _parse_sheet(sheet: Worksheet) -> Iterable[AcceptanceTemplateItem]:
    merged_lookup = _build_merged_lookup(sheet)
    current_section = ("unknown", "未识别分区")

    for row_index in range(1, sheet.max_row + 1):
        first_cell = _read_cell(sheet, row_index, 1, merged_lookup)
        first_text = _normalize_text(first_cell)

        if first_text:
            for key, value in SECTION_MAP.items():
                if key in first_text:
                    current_section = value
                    break

        if first_text == "序号":
            continue

        sequence_no = _coerce_int(first_cell)
        if sequence_no is None:
            continue

        owner = _normalize_text(_read_cell(sheet, row_index, 10, merged_lookup))
        photo_rule = " / ".join(
            _dedupe_preserve_order(
                [
                    _normalize_text(_read_cell(sheet, row_index, 11, merged_lookup)),
                    _normalize_text(_read_cell(sheet, row_index, 12, merged_lookup)),
                ]
            )
        )

        yield AcceptanceTemplateItem(
            line_id=f"{current_section[0]}-{sequence_no:03d}",
            section=current_section[0],
            section_label=current_section[1],
            sequence_no=sequence_no,
            primary_category=_normalize_text(_read_cell(sheet, row_index, 2, merged_lookup)),
            secondary_category=_normalize_text(_read_cell(sheet, row_index, 3, merged_lookup)),
            spec_name=clean_display_text(_normalize_text(_read_cell(sheet, row_index, 4, merged_lookup))),
            detail=clean_display_text(_normalize_text(_read_cell(sheet, row_index, 5, merged_lookup))),
            unit=_normalize_text(_read_cell(sheet, row_index, 6, merged_lookup)),
            quantity=_coerce_float(_read_cell(sheet, row_index, 7, merged_lookup)),
            days=_coerce_int(_read_cell(sheet, row_index, 8, merged_lookup)),
            photo_rule=photo_rule,
            owner=owner,
            source_sheet=sheet.title,
            source_row=row_index,
        )


def _build_merged_lookup(sheet: Worksheet) -> dict[tuple[int, int], tuple[int, int]]:
    lookup: dict[tuple[int, int], tuple[int, int]] = {}
    for cell_range in sheet.merged_cells.ranges:
        min_col, min_row, max_col, max_row = cell_range.bounds
        top_left = (min_row, min_col)
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                lookup[(row, col)] = top_left
    return lookup


def _read_cell(
    sheet: Worksheet,
    row: int,
    col: int,
    merged_lookup: dict[tuple[int, int], tuple[int, int]],
):
    target = merged_lookup.get((row, col), (row, col))
    return sheet.cell(target[0], target[1]).value


def _normalize_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return " ".join(value.replace("\n", " ").split())
    if isinstance(value, (int, float)):
        if value == 0:
            return ""
        return str(value)
    return str(value).strip()


def _coerce_int(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _coerce_float(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result
