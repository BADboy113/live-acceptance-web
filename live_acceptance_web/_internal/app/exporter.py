from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from pathlib import Path
from shutil import copy2
import re
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell import Cell
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import AcceptanceTemplateItem, ProjectRecord
from .display_text import clean_display_text
from .project_views import active_project_items


DEFAULT_HEADER_FILL = PatternFill("solid", fgColor="FFFFC000")
DEFAULT_GRID_BORDER = Border(
    left=Side(style="thin", color="000000"),
    right=Side(style="thin", color="000000"),
    top=Side(style="thin", color="000000"),
    bottom=Side(style="thin", color="000000"),
)
DEFAULT_ALIGNMENT = Alignment(horizontal="center", vertical="center")
DEFAULT_FONT = Font(name="Microsoft YaHei")
DETAIL_ROW_HEIGHT = 78
IMAGE_WIDTH = 100
IMAGE_HEIGHT = 72
EMBED_MAX_WIDTH = 1280
EMBED_MAX_HEIGHT = 960
EMBED_JPEG_QUALITY = 72
ARCHIVE_MAX_WIDTH = 1600
ARCHIVE_MAX_HEIGHT = 1600
ARCHIVE_JPEG_QUALITY = 78
REFERENCE_TEMPLATE_CANDIDATES = [
    Path(r"C:\Users\111\Desktop\冠军杯每日验收.xlsx"),
    Path(r"C:\Users\111\Downloads\冠军杯每日验收.xlsx"),
]

try:
    from PIL import Image as PILImage
    from PIL import ImageOps
except ImportError:  # pragma: no cover - optional dependency fallback
    PILImage = None
    ImageOps = None

if PILImage is not None:
    try:
        RESAMPLE_LANCZOS = PILImage.Resampling.LANCZOS
    except AttributeError:  # pragma: no cover - Pillow < 9.1
        RESAMPLE_LANCZOS = PILImage.LANCZOS
else:
    RESAMPLE_LANCZOS = None


@dataclass
class ReferenceStyles:
    header_a: Cell | None = None
    header_b: Cell | None = None
    date_header: Cell | None = None
    personnel_a: Cell | None = None
    personnel_b: Cell | None = None
    personnel_day: Cell | None = None
    section_a: Cell | None = None
    section_b: Cell | None = None
    equipment_a: Cell | None = None
    equipment_b: Cell | None = None
    equipment_day: Cell | None = None
    width_a: float = 58.4023
    width_b: float = 15.2422
    width_day_primary: float = 13.6719
    width_day_secondary: float = 13.0
    default_row_height: float = 18.0


def export_project_acceptance_workbook(project: ProjectRecord, output_root: Path) -> Path:
    output_root.mkdir(parents=True, exist_ok=True)
    output_path = output_root / f"{project.project_id}_每日验收导出.xlsx"
    originals_root = output_root / "originals"
    originals_root.mkdir(parents=True, exist_ok=True)
    embedded_root = output_root / "_embedded"
    embedded_root.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "工作表1"
    sheet.sheet_view.showGridLines = False

    styles = _load_reference_styles()
    active_items = active_project_items(project)
    slot_map = {(slot.project_item_line_id, slot.date_value.isoformat(), slot.phase): slot for slot in project.slot_records}

    _setup_sheet(sheet, project, styles)
    current_row = 2
    current_row = _write_personnel_rows(sheet, current_row, active_items, project, slot_map, styles, originals_root, embedded_root)
    current_row = _write_section_title(sheet, current_row, "设备要求", project, styles)
    _write_equipment_rows(sheet, current_row, active_items, project, slot_map, styles, originals_root, embedded_root)

    workbook.save(output_path)
    return output_path


def export_project_photo_archive(project: ProjectRecord, output_root: Path) -> Path:
    output_root.mkdir(parents=True, exist_ok=True)
    output_path = output_root / f"{project.project_id}_照片归档.zip"

    archive_image_root = output_root / "_archive_embedded"
    archive_image_root.mkdir(parents=True, exist_ok=True)

    active_items = active_project_items(project)
    item_map = {item.line_id: item for item in active_items}
    used_names: dict[str, int] = {}
    used_folders: dict[str, int] = {}
    slot_folder_map: dict[tuple[str, str], str] = {}

    with ZipFile(output_path, "w", compression=ZIP_DEFLATED) as archive:
        root_folder = f"{_safe_zip_token(project.name or project.project_id)}/"
        archive.writestr(root_folder, "")

        for active_date in project.active_dates:
            day_folder = f"{root_folder}{active_date.isoformat()}/"
            personnel_folder = f"{day_folder}人员/"
            equipment_folder = f"{day_folder}设备/"
            archive.writestr(day_folder, "")
            archive.writestr(personnel_folder, "")
            archive.writestr(equipment_folder, "")

            for slot in project.slot_records:
                if slot.date_value != active_date or not slot.photo_path:
                    continue
                item = item_map.get(slot.project_item_line_id)
                if item is None:
                    continue

                image_path = Path(slot.photo_path)
                if not image_path.exists():
                    continue

                folder = personnel_folder if item.section == "personnel" else equipment_folder
                folder_key = (active_date.isoformat(), item.line_id)
                item_folder = slot_folder_map.get(folder_key)
                if item_folder is None:
                    item_folder = _dedupe_archive_folder(folder, _slot_folder_name(item), used_folders)
                    slot_folder_map[folder_key] = item_folder
                    archive.writestr(item_folder, "")

                display_name = _slot_export_name(item, slot.phase)
                optimized_path = _build_archive_image(image_path, archive_image_root, f"{slot.slot_id}_{display_name}")
                source_path = optimized_path or image_path
                suffix = source_path.suffix.lower() or ".jpg"
                archive_name = _dedupe_archive_name(item_folder, f"{display_name}{suffix}", used_names)
                archive.write(source_path, archive_name)

    return output_path


def _load_reference_styles() -> ReferenceStyles:
    for candidate in _resolve_reference_candidates():
        if not candidate.exists():
            continue
        workbook = load_workbook(candidate)
        sheet = workbook[workbook.sheetnames[0]]
        return ReferenceStyles(
            header_a=sheet["A1"],
            header_b=sheet["B1"],
            date_header=sheet["C1"],
            personnel_a=sheet["A2"],
            personnel_b=sheet["B2"],
            personnel_day=sheet["C2"],
            section_a=sheet["A16"],
            section_b=sheet["B16"],
            equipment_a=sheet["A17"],
            equipment_b=sheet["B17"],
            equipment_day=sheet["C17"],
            width_a=sheet.column_dimensions["A"].width or 58.4023,
            width_b=sheet.column_dimensions["B"].width or 15.2422,
            width_day_primary=sheet.column_dimensions["C"].width or 13.6719,
            width_day_secondary=sheet.column_dimensions["D"].width or 13.0,
            default_row_height=sheet.sheet_format.defaultRowHeight or 18.0,
        )
    return ReferenceStyles()


def _resolve_reference_candidates() -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    for candidate in REFERENCE_TEMPLATE_CANDIDATES:
        if candidate not in seen:
            resolved.append(candidate)
            seen.add(candidate)
    for folder in (Path(r"C:\Users\111\Desktop"), Path(r"C:\Users\111\Downloads")):
        if not folder.exists():
            continue
        for pattern in ("*每日验收*.xlsx", "*验收*.xlsx", "*.xlsx"):
            for path in sorted(folder.glob(pattern), key=lambda item: item.stat().st_size, reverse=True):
                if path not in seen:
                    resolved.append(path)
                    seen.add(path)
    return resolved


def _setup_sheet(sheet, project: ProjectRecord, styles: ReferenceStyles) -> None:
    _write_styled_cell(sheet["A1"], "人员要求", styles.header_a, fill_default=DEFAULT_HEADER_FILL)
    _write_styled_cell(sheet["B1"], "对应人员", styles.header_b, fill_default=DEFAULT_HEADER_FILL)
    sheet.column_dimensions["A"].width = styles.width_a
    sheet.column_dimensions["B"].width = styles.width_b
    sheet.sheet_format.defaultRowHeight = styles.default_row_height

    current_col = 3
    for day in project.active_dates:
        date_cell = sheet.cell(1, current_col)
        blank_cell = sheet.cell(1, current_col + 1)
        _write_styled_cell(date_cell, day, styles.date_header)
        date_cell.number_format = "yyyy-mm-dd"
        _write_styled_cell(blank_cell, "", styles.date_header)
        sheet.column_dimensions[get_column_letter(current_col)].width = styles.width_day_primary
        sheet.column_dimensions[get_column_letter(current_col + 1)].width = styles.width_day_secondary
        current_col += 2
    sheet.freeze_panes = "C2"


def _write_personnel_rows(
    sheet,
    start_row: int,
    active_items: list[AcceptanceTemplateItem],
    project: ProjectRecord,
    slot_map: dict,
    styles: ReferenceStyles,
    originals_root: Path,
    embedded_root: Path,
) -> int:
    row = start_row
    for item in [entry for entry in active_items if entry.section == "personnel"]:
        _write_left_cells(sheet, row, _personnel_left_label(item), _personnel_right_label(item), styles.personnel_a, styles.personnel_b)
        _write_personnel_day_cells(sheet, row, item, project, slot_map, styles, originals_root, embedded_root)
        sheet.row_dimensions[row].height = DETAIL_ROW_HEIGHT
        row += 1
    return row


def _write_equipment_rows(
    sheet,
    start_row: int,
    active_items: list[AcceptanceTemplateItem],
    project: ProjectRecord,
    slot_map: dict,
    styles: ReferenceStyles,
    originals_root: Path,
    embedded_root: Path,
) -> int:
    row = start_row
    for item in [entry for entry in active_items if entry.section == "equipment"]:
        _write_left_cells(sheet, row, _equipment_left_label(item), _equipment_right_label(item), styles.equipment_a, styles.equipment_b)
        _write_equipment_day_cells(sheet, row, item, project, slot_map, styles, originals_root, embedded_root)
        sheet.row_dimensions[row].height = DETAIL_ROW_HEIGHT
        row += 1
    return row


def _write_section_title(sheet, row: int, title: str, project: ProjectRecord, styles: ReferenceStyles) -> int:
    _write_styled_cell(sheet.cell(row, 1), title, styles.section_a, fill_default=DEFAULT_HEADER_FILL)
    _write_styled_cell(sheet.cell(row, 2), "", styles.section_b)
    current_col = 3
    for _day in project.active_dates:
        _write_styled_cell(sheet.cell(row, current_col), "", styles.date_header)
        _write_styled_cell(sheet.cell(row, current_col + 1), "", styles.date_header)
        current_col += 2
    return row + 1


def _write_left_cells(sheet, row: int, left_text: str, right_text: str, left_template: Cell | None, right_template: Cell | None) -> None:
    _write_styled_cell(sheet.cell(row, 1), left_text, left_template)
    _write_styled_cell(sheet.cell(row, 2), right_text, right_template)


def _write_personnel_day_cells(
    sheet,
    row: int,
    item: AcceptanceTemplateItem,
    project: ProjectRecord,
    slot_map: dict,
    styles: ReferenceStyles,
    originals_root: Path,
    embedded_root: Path,
) -> None:
    current_col = 3
    for day in project.active_dates:
        start_slot = slot_map.get((item.line_id, day.isoformat(), "start"))
        end_slot = slot_map.get((item.line_id, day.isoformat(), "end"))
        _write_image_cell(sheet, row, current_col, start_slot, styles.personnel_day, originals_root, embedded_root)
        _write_image_cell(sheet, row, current_col + 1, end_slot, styles.personnel_day, originals_root, embedded_root)
        current_col += 2


def _write_equipment_day_cells(
    sheet,
    row: int,
    item: AcceptanceTemplateItem,
    project: ProjectRecord,
    slot_map: dict,
    styles: ReferenceStyles,
    originals_root: Path,
    embedded_root: Path,
) -> None:
    current_col = 3
    for day in project.active_dates:
        slot = slot_map.get((item.line_id, day.isoformat(), "general"))
        _write_image_cell(sheet, row, current_col, slot, styles.equipment_day, originals_root, embedded_root)
        _write_blank_cell(sheet, row, current_col + 1, styles.equipment_day)
        current_col += 2


def _write_image_cell(sheet, row: int, col: int, slot, template: Cell | None, originals_root: Path, embedded_root: Path) -> None:
    cell = sheet.cell(row, col)
    _write_styled_cell(cell, "", template)
    if slot is None or not slot.photo_path:
        return
    image_path = Path(slot.photo_path)
    if not image_path.exists():
        return
    exported_original = _copy_original_image(image_path, originals_root, slot.slot_id)
    if exported_original is not None:
        cell.hyperlink = exported_original.resolve().as_uri()
    embedded_path = _build_embedded_image(image_path, embedded_root, slot.slot_id)
    image = _make_scaled_image(embedded_path or image_path, IMAGE_WIDTH, IMAGE_HEIGHT)
    if image is not None:
        sheet.add_image(image, f"{get_column_letter(col)}{row}")


def _write_blank_cell(sheet, row: int, col: int, template: Cell | None) -> None:
    _write_styled_cell(sheet.cell(row, col), "", template)


def _write_styled_cell(target: Cell, value, template: Cell | None, *, fill_default: PatternFill | None = None) -> None:
    target.value = value
    if template is not None:
        target._style = copy(template._style)
        if template.font is not None:
            target.font = copy(template.font)
        if template.fill is not None:
            target.fill = copy(template.fill)
        if template.border is not None:
            target.border = copy(template.border)
        if template.alignment is not None:
            target.alignment = copy(template.alignment)
        return
    target.font = copy(DEFAULT_FONT)
    target.border = copy(DEFAULT_GRID_BORDER)
    target.alignment = copy(DEFAULT_ALIGNMENT)
    target.fill = copy(fill_default) if fill_default is not None else PatternFill(fill_type=None)


def _personnel_left_label(item: AcceptanceTemplateItem) -> str:
    return item.detail or item.spec_name or item.secondary_category or item.primary_category or item.line_id


def _personnel_right_label(item: AcceptanceTemplateItem) -> str:
    if item.quantity is not None:
        whole = int(item.quantity)
        return str(whole if float(whole) == float(item.quantity) else item.quantity)
    return ""


def _equipment_left_label(item: AcceptanceTemplateItem) -> str:
    return item.secondary_category or item.spec_name or item.primary_category or item.line_id


def _equipment_right_label(item: AcceptanceTemplateItem) -> str:
    if item.detail:
        return item.detail
    if item.quantity is not None:
        whole = int(item.quantity)
        return str(whole if float(whole) == float(item.quantity) else item.quantity)
    return ""


def _copy_original_image(image_path: Path, originals_root: Path, slot_id: str) -> Path | None:
    try:
        destination = originals_root / f"{slot_id}{image_path.suffix.lower()}"
        copy2(image_path, destination)
        return destination
    except Exception:
        return None


def _make_scaled_image(image_path: Path, width: int, height: int) -> XLImage | None:
    try:
        image = XLImage(str(image_path))
        source_width = image.width or width
        source_height = image.height or height
        scale = min(width / source_width, height / source_height)
        image.width = max(1, int(source_width * scale))
        image.height = max(1, int(source_height * scale))
        return image
    except Exception:
        return None


def _build_embedded_image(image_path: Path, embedded_root: Path, slot_id: str) -> Path | None:
    if PILImage is None or ImageOps is None:
        return image_path

    try:
        embedded_root.mkdir(parents=True, exist_ok=True)
        destination = embedded_root / f"{_safe_file_token(slot_id)}.jpg"
        with PILImage.open(image_path) as source:
            normalized = ImageOps.exif_transpose(source)
            if normalized.mode not in {"RGB", "L"}:
                background = PILImage.new("RGB", normalized.size, "white")
                alpha = normalized.getchannel("A") if "A" in normalized.getbands() else None
                background.paste(normalized, mask=alpha)
                normalized = background
            elif normalized.mode == "L":
                normalized = normalized.convert("RGB")

            normalized.thumbnail((EMBED_MAX_WIDTH, EMBED_MAX_HEIGHT), RESAMPLE_LANCZOS)
            normalized.save(
                destination,
                format="JPEG",
                quality=EMBED_JPEG_QUALITY,
                optimize=True,
                progressive=True,
            )
        return destination
    except Exception:
        return image_path


def _safe_file_token(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value)


def _safe_zip_token(value: str) -> str:
    cleaned = clean_display_text(value).strip()
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "项目照片"


def _slot_folder_name(item: AcceptanceTemplateItem) -> str:
    if item.section == "equipment":
        return _equipment_folder_name(item)
    return _safe_zip_token(
        clean_display_text(item.detail or item.spec_name or item.secondary_category or item.primary_category or item.line_id)
    )


def _slot_export_name(item: AcceptanceTemplateItem, phase: str) -> str:
    base_name = clean_display_text(item.detail or item.spec_name or item.secondary_category or item.primary_category or item.line_id)
    phase_suffix = ""
    if item.section == "personnel":
        phase_suffix = "上班" if phase == "start" else "下班" if phase == "end" else ""
    return _safe_zip_token(f"{base_name}{phase_suffix}")


def _equipment_folder_name(item: AcceptanceTemplateItem) -> str:
    secondary = clean_display_text(item.secondary_category)
    spec_name = clean_display_text(item.spec_name)
    detail = clean_display_text(item.detail)

    explicit_map = {
        "电视机": "电视",
        "OB设备": "OB电脑",
        "不间断电源UPS": "UPS",
        "音频控制设备": "调音台",
        "音频控制台": "调音台",
    }
    for candidate in (secondary, spec_name):
        if candidate in explicit_map:
            return _safe_zip_token(explicit_map[candidate])

    if "调音台" in detail or "调音台" in spec_name:
        return "调音台"
    if "OB" in secondary or "OB" in detail or "OB" in spec_name:
        return "OB电脑"
    if secondary:
        return _safe_zip_token(secondary)
    if spec_name:
        return _safe_zip_token(spec_name)
    return _safe_zip_token(detail or item.primary_category or item.line_id)


def _dedupe_archive_name(folder: str, file_name: str, used_names: dict[str, int]) -> str:
    stem = Path(file_name).stem
    suffix = Path(file_name).suffix
    candidate = file_name
    key = f"{folder}{candidate}".lower()
    if key not in used_names:
        used_names[key] = 1
        return f"{folder}{candidate}"

    index = 2
    while True:
        candidate = f"{stem}_{index}{suffix}"
        key = f"{folder}{candidate}".lower()
        if key not in used_names:
            used_names[key] = 1
            return f"{folder}{candidate}"
        index += 1


def _dedupe_archive_folder(parent_folder: str, folder_name: str, used_folders: dict[str, int]) -> str:
    candidate = folder_name
    key = f"{parent_folder}{candidate}/".lower()
    if key not in used_folders:
        used_folders[key] = 1
        return f"{parent_folder}{candidate}/"

    index = 2
    while True:
        candidate = f"{folder_name}_{index}"
        key = f"{parent_folder}{candidate}/".lower()
        if key not in used_folders:
            used_folders[key] = 1
            return f"{parent_folder}{candidate}/"
        index += 1


def _build_archive_image(image_path: Path, archive_root: Path, slot_token: str) -> Path | None:
    if PILImage is None or ImageOps is None:
        return image_path

    try:
        archive_root.mkdir(parents=True, exist_ok=True)
        destination = archive_root / f"{_safe_file_token(slot_token)}.jpg"
        with PILImage.open(image_path) as source:
            normalized = ImageOps.exif_transpose(source)
            if normalized.mode not in {"RGB", "L"}:
                background = PILImage.new("RGB", normalized.size, "white")
                alpha = normalized.getchannel("A") if "A" in normalized.getbands() else None
                background.paste(normalized, mask=alpha)
                normalized = background
            elif normalized.mode == "L":
                normalized = normalized.convert("RGB")

            normalized.thumbnail((ARCHIVE_MAX_WIDTH, ARCHIVE_MAX_HEIGHT), RESAMPLE_LANCZOS)
            normalized.save(
                destination,
                format="JPEG",
                quality=ARCHIVE_JPEG_QUALITY,
                optimize=True,
                progressive=True,
            )
        return destination
    except Exception:
        return image_path
