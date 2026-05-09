from __future__ import annotations

import json
import os
import socket
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import qrcode
import qrcode.image.svg

from .display_text import clean_display_text
from .exporter import export_project_acceptance_workbook, export_project_photo_archive
from .models import (
    AcceptanceTemplateItem,
    ManualAcceptanceItemInput,
    ProjectCreateRequest,
    ProjectRecord,
    TemplatePreview,
)
from .project_views import build_project_detail_view
from .storage import (
    ProjectStorage,
    build_default_slots,
    compute_active_dates,
    compute_active_dates_for_project,
    ensure_project_slots,
    reconcile_project_slots,
    restore_project_media,
)
from .template_parser import parse_acceptance_template


APP_ROOT = Path(__file__).resolve().parent
APP_ROOT = Path(os.getenv("APP_SOURCE_ROOT", str(APP_ROOT))).resolve()
PROJECT_ROOT = Path(os.getenv("APP_PROJECT_ROOT", str(APP_ROOT.parent))).resolve()
RUNTIME_ROOT = Path(os.getenv("APP_RUNTIME_ROOT", str(PROJECT_ROOT / "runtime"))).resolve()
DATA_ROOT = RUNTIME_ROOT / "data"
UPLOADS_ROOT = RUNTIME_ROOT / "uploads"
EXPORT_ROOT = RUNTIME_ROOT / "exports"
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
SECTION_LABELS = {
    "equipment": "设备类验收",
    "personnel": "人员类验收",
}

app = FastAPI(title="直播项目照片验收系统原型")
app.mount("/static", StaticFiles(directory=APP_ROOT / "static"), name="static")
app.mount("/runtime", StaticFiles(directory=RUNTIME_ROOT), name="runtime")

templates = Jinja2Templates(directory=str(APP_ROOT / "templates"))
storage = ProjectStorage(DATA_ROOT)


def _env_port(default: int = 8000) -> int:
    raw = os.getenv("APP_PORT", "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _preferred_access_host() -> str:
    return os.getenv("APP_PREFERRED_ACCESS_HOST", "").strip()


def _is_private_ipv4(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(part) for part in parts]
    except ValueError:
        return False
    if nums[0] == 10:
        return True
    if nums[0] == 192 and nums[1] == 168:
        return True
    if nums[0] == 172 and 16 <= nums[1] <= 31:
        return True
    return False


def _get_private_ipv4_addresses() -> list[str]:
    addresses: set[str] = set()
    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            if _is_private_ipv4(ip):
                addresses.add(ip)
    except OSError:
        pass

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if _is_private_ipv4(ip):
                addresses.add(ip)
    except OSError:
        pass

    return sorted(addresses)


def _build_access_urls(request: Request) -> dict[str, object]:
    scheme = request.url.scheme
    port = request.url.port or _env_port(443 if scheme == "https" else 80)
    preferred_host = _preferred_access_host()
    lan_urls = [f"{scheme}://{ip}:{port}" for ip in _get_private_ipv4_addresses()]
    if preferred_host:
        preferred_url = f"{scheme}://{preferred_host}:{port}"
        lan_urls = [preferred_url, *[url for url in lan_urls if url != preferred_url]]
    return {
        "local_url": f"{scheme}://127.0.0.1:{port}",
        "lan_urls": lan_urls,
    }


def _build_mobile_scan_url(request: Request, mobile_path: str) -> str:
    access = _build_access_urls(request)
    base_url = access["lan_urls"][0] if access["lan_urls"] else access["local_url"]
    return f"{base_url}{mobile_path}"


def _redirect_target(project_id: str, date_value: str, return_to: str | None, return_anchor: str | None = None) -> str:
    if return_to == "mobile":
        base = f"/m/projects/{project_id}?date_value={date_value}"
    else:
        base = f"/projects/{project_id}?date_value={date_value}"
    if return_anchor:
        return f"{base}#{return_anchor}"
    return base


def _parse_excluded_dates(raw_text: str) -> list[date]:
    values: list[date] = []
    for chunk in raw_text.replace("，", ",").split(","):
        text = chunk.strip()
        if not text:
            continue
        try:
            values.append(date.fromisoformat(text))
        except ValueError as exc:
            raise ValueError(f"额外休息日格式不正确：{text}") from exc
    return values


def _project_item_summary(items: list[AcceptanceTemplateItem]) -> dict[str, int]:
    return {
        "item_count": len(items),
        "equipment_count": sum(1 for item in items if item.section == "equipment"),
        "personnel_count": sum(1 for item in items if item.section == "personnel"),
        "unknown_count": sum(1 for item in items if item.section == "unknown"),
    }


def _is_manual_item(item: AcceptanceTemplateItem) -> bool:
    return item.source_sheet == "手动添加" or item.line_id.startswith("manual-")


def _split_project_items(project: ProjectRecord) -> tuple[list[AcceptanceTemplateItem], list[AcceptanceTemplateItem]]:
    template_items = [item for item in project.items if not _is_manual_item(item)]
    manual_items = [item for item in project.items if _is_manual_item(item)]
    return template_items, manual_items


def _project_source_label(template_preview: TemplatePreview | None, manual_items: list[ManualAcceptanceItemInput]) -> str:
    has_manual = any(_sanitize_manual_item_input(item) is not None for item in manual_items)
    if template_preview and has_manual:
        return f"{template_preview.source_filename} + 手动补充"
    if template_preview:
        return template_preview.source_filename
    if has_manual:
        return "手动录入"
    return "未命名来源"


def _build_template_preview_from_project(project: ProjectRecord) -> TemplatePreview:
    sanitized_items = [
        item.model_copy(
            update={
                "spec_name": clean_display_text(item.spec_name),
                "detail": clean_display_text(item.detail),
            }
        )
        for item in project.items
    ]
    summary = _project_item_summary(sanitized_items)
    return TemplatePreview(
        source_filename=project.template_source_filename,
        section_counts={
            "equipment": summary["equipment_count"],
            "personnel": summary["personnel_count"],
            "unknown": summary["unknown_count"],
        },
        item_count=summary["item_count"],
        items=sanitized_items,
        warnings=[],
    )


def _extract_manual_item_inputs(project: ProjectRecord) -> list[ManualAcceptanceItemInput]:
    _, manual_items = _split_project_items(project)
    return [
        ManualAcceptanceItemInput(
            line_id=item.line_id,
            section=item.section,
            primary_category=item.primary_category,
            secondary_category=item.secondary_category,
            spec_name=item.spec_name,
            detail=item.detail,
            unit=item.unit,
            quantity=item.quantity,
            days=item.days,
            photo_rule=item.photo_rule,
            owner=item.owner,
        )
        for item in manual_items
        if item.section in {"equipment", "personnel"}
    ]


def _sanitize_manual_item_input(item: ManualAcceptanceItemInput) -> ManualAcceptanceItemInput | None:
    sanitized = item.model_copy(
        update={
            "line_id": (item.line_id or "").strip(),
            "primary_category": clean_display_text(item.primary_category),
            "secondary_category": clean_display_text(item.secondary_category),
            "spec_name": clean_display_text(item.spec_name),
            "detail": clean_display_text(item.detail),
            "unit": clean_display_text(item.unit),
            "photo_rule": clean_display_text(item.photo_rule),
            "owner": clean_display_text(item.owner),
        }
    )
    if not any(
        [
            sanitized.primary_category,
            sanitized.secondary_category,
            sanitized.spec_name,
            sanitized.detail,
            sanitized.photo_rule,
            sanitized.owner,
            sanitized.unit,
            sanitized.quantity is not None,
            sanitized.days is not None,
        ]
    ):
        return None
    if not (sanitized.detail or sanitized.spec_name or sanitized.secondary_category or sanitized.primary_category):
        raise ValueError("手动验收项至少需要填写名称或分类信息。")
    return sanitized


def _build_manual_acceptance_items(
    manual_items: list[ManualAcceptanceItemInput],
    *,
    template_items: list[AcceptanceTemplateItem] | None = None,
    existing_manual_items: list[AcceptanceTemplateItem] | None = None,
) -> list[AcceptanceTemplateItem]:
    template_items = template_items or []
    existing_manual_items = existing_manual_items or []
    existing_manual_map = {item.line_id: item for item in existing_manual_items}

    next_sequence = {
        "equipment": max(
            [item.sequence_no or 0 for item in [*template_items, *existing_manual_items] if item.section == "equipment"],
            default=0,
        )
        + 1,
        "personnel": max(
            [item.sequence_no or 0 for item in [*template_items, *existing_manual_items] if item.section == "personnel"],
            default=0,
        )
        + 1,
    }

    built: list[AcceptanceTemplateItem] = []
    for raw_item in manual_items:
        item = _sanitize_manual_item_input(raw_item)
        if item is None:
            continue

        existing = existing_manual_map.get(item.line_id) if item.line_id else None
        if existing and existing.section == item.section:
            line_id = existing.line_id
            sequence_no = existing.sequence_no
        else:
            line_id = item.line_id or f"manual-{item.section}-{uuid4().hex[:8]}"
            sequence_no = next_sequence[item.section]
            next_sequence[item.section] += 1

        built.append(
            AcceptanceTemplateItem(
                line_id=line_id,
                section=item.section,
                section_label=SECTION_LABELS[item.section],
                sequence_no=sequence_no,
                primary_category=item.primary_category,
                secondary_category=item.secondary_category,
                spec_name=item.spec_name,
                detail=item.detail,
                unit=item.unit,
                quantity=item.quantity,
                days=item.days,
                photo_rule=item.photo_rule,
                owner=item.owner,
                source_sheet="手动添加",
                source_row=0,
            )
        )
    return built


def _combine_acceptance_items(payload: ProjectCreateRequest) -> list[AcceptanceTemplateItem]:
    template_items = payload.template_preview.items if payload.template_preview else []
    manual_items = _build_manual_acceptance_items(payload.manual_items, template_items=template_items)
    combined = [*template_items, *manual_items]
    if not combined:
        raise ValueError("请先导入验收模板，或至少手动添加一条验收项。")
    return combined


def _parse_manual_items_json(raw_text: str) -> list[ManualAcceptanceItemInput]:
    text = raw_text.strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("手动验收项数据格式不正确。") from exc
    if not isinstance(payload, list):
        raise ValueError("手动验收项数据格式不正确。")
    return [ManualAcceptanceItemInput.model_validate(item) for item in payload]


def _apply_project_item_summary(project: ProjectRecord) -> ProjectRecord:
    summary = _project_item_summary(project.items)
    project.item_count = summary["item_count"]
    project.equipment_count = summary["equipment_count"]
    project.personnel_count = summary["personnel_count"]
    return project


def _replace_manual_items(project: ProjectRecord, manual_items: list[ManualAcceptanceItemInput]) -> ProjectRecord:
    template_items, existing_manual_items = _split_project_items(project)
    rebuilt_manual_items = _build_manual_acceptance_items(
        manual_items,
        template_items=template_items,
        existing_manual_items=existing_manual_items,
    )
    project.items = [*template_items, *rebuilt_manual_items]
    project.excluded_item_line_ids = [line_id for line_id in project.excluded_item_line_ids if any(item.line_id == line_id for item in project.items)]
    return _apply_project_item_summary(project)


def _refresh_project_source_label(project: ProjectRecord) -> ProjectRecord:
    template_items, manual_items = _split_project_items(project)
    has_template = bool(template_items)
    has_manual = bool(manual_items)
    if has_template and has_manual:
        base = project.template_source_filename.replace(" + 手动补充", "")
        if base == "手动录入":
            base = "模板导入"
        project.template_source_filename = f"{base} + 手动补充"
    elif has_template:
        project.template_source_filename = project.template_source_filename.replace(" + 手动补充", "") or "模板导入"
    elif has_manual:
        project.template_source_filename = "手动录入"
    else:
        project.template_source_filename = "未命名来源"
    return project


def _build_payload_from_form(
    project: ProjectRecord,
    *,
    name: str,
    code: str,
    owner: str,
    project_type: str,
    single_date_raw: str,
    start_date_raw: str,
    end_date_raw: str,
    excluded_dates_text: str,
    notes: str,
    rest_weekdays: list[int],
) -> ProjectCreateRequest:
    single_date_value = date.fromisoformat(single_date_raw) if single_date_raw else None
    start_date_value = date.fromisoformat(start_date_raw) if start_date_raw else None
    end_date_value = date.fromisoformat(end_date_raw) if end_date_raw else None

    return ProjectCreateRequest(
        name=name.strip(),
        code=code.strip(),
        owner=owner.strip(),
        project_type=project_type,
        single_date=single_date_value if project_type == "single" else None,
        start_date=start_date_value if project_type == "long_term" else None,
        end_date=end_date_value if project_type == "long_term" else None,
        rest_weekdays=rest_weekdays if project_type == "long_term" else [],
        excluded_dates=_parse_excluded_dates(excluded_dates_text) if project_type == "long_term" else [],
        notes=notes.strip(),
        template_preview=_build_template_preview_from_project(project),
    )


def _update_project_from_payload(project: ProjectRecord, payload: ProjectCreateRequest) -> ProjectRecord:
    active_dates = compute_active_dates(payload)
    existing_slots = list(project.slot_records)

    project.name = payload.name
    project.code = payload.code
    project.owner = payload.owner
    project.project_type = payload.project_type
    project.single_date = payload.single_date
    project.start_date = payload.start_date
    project.end_date = payload.end_date
    project.rest_weekdays = payload.rest_weekdays
    project.excluded_dates = payload.excluded_dates
    project.notes = payload.notes
    project.active_dates = active_dates
    project.slot_records = reconcile_project_slots(project, existing_slots)
    return project


def _edit_context(request: Request, project: ProjectRecord, error_message: str = "") -> dict[str, object]:
    template_items, _ = _split_project_items(project)
    active_items = [
        item
        for item in project.items
        if item.line_id not in set(project.excluded_item_line_ids)
    ]
    existing_manual_items = _extract_manual_item_inputs(project)
    return {
        "project": project,
        "access": _build_access_urls(request),
        "error_message": error_message,
        "template_preview": _build_template_preview_from_project(project),
        "template_only_items": template_items,
        "active_item_count": len(active_items),
        "inactive_item_count": len(project.items) - len(active_items),
        "rest_weekdays": set(project.rest_weekdays),
        "excluded_dates_text": ", ".join(value.isoformat() for value in project.excluded_dates),
        "enabled_line_ids": {item.line_id for item in active_items},
        "existing_manual_items_json": json.dumps(
            [item.model_dump(mode="json") for item in existing_manual_items],
            ensure_ascii=False,
        ),
        "today": datetime.now().date().isoformat(),
    }


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "projects": storage.list_projects(),
            "today": datetime.now().date().isoformat(),
            "access": _build_access_urls(request),
        },
    )


@app.get("/projects/{project_id}", response_class=HTMLResponse)
def project_detail(request: Request, project_id: str, date_value: str | None = None) -> HTMLResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    parsed_date: date | None = None
    if date_value:
        try:
            parsed_date = date.fromisoformat(date_value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="日期参数格式不正确。") from exc

    detail_view = build_project_detail_view(ensure_project_slots(project), parsed_date)
    mobile_path = f"/m/projects/{project_id}?date_value={detail_view.selected_date.isoformat()}"
    return templates.TemplateResponse(
        request,
        "project_detail.html",
        {
            "detail": detail_view,
            "home_href": "/",
            "export_href": f"/projects/{project_id}/export",
            "photo_archive_href": f"/projects/{project_id}/photos-archive",
            "mobile_href": mobile_path,
            "mobile_scan_url": _build_mobile_scan_url(request, mobile_path),
            "access": _build_access_urls(request),
        },
    )


@app.get("/projects/{project_id}/edit", response_class=HTMLResponse)
def edit_project_page(request: Request, project_id: str) -> HTMLResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")
    return templates.TemplateResponse(request, "edit_project.html", _edit_context(request, project))


@app.post("/projects/{project_id}/edit")
def update_project_from_form(
    request: Request,
    project_id: str,
    name: str = Form(...),
    code: str = Form(""),
    owner: str = Form(""),
    project_type: str = Form(...),
    single_date: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    excluded_dates_text: str = Form(""),
    notes: str = Form(""),
    rest_weekdays: list[int] = Form(default=[]),
    enabled_line_ids: list[str] = Form(default=[]),
    manual_items_json: str = Form(""),
) -> RedirectResponse | HTMLResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    try:
        manual_items = _parse_manual_items_json(manual_items_json)
        project = _replace_manual_items(project, manual_items)
        project = _refresh_project_source_label(project)

        payload = _build_payload_from_form(
            project,
            name=name,
            code=code,
            owner=owner,
            project_type=project_type,
            single_date_raw=single_date,
            start_date_raw=start_date,
            end_date_raw=end_date,
            excluded_dates_text=excluded_dates_text,
            notes=notes,
            rest_weekdays=rest_weekdays,
        )
        project = _update_project_from_payload(project, payload)
        project.excluded_item_line_ids = [
            item.line_id for item in project.items if item.line_id not in set(enabled_line_ids)
        ]
        project.slot_records = reconcile_project_slots(project, project.slot_records)
        restore_project_media(project, UPLOADS_ROOT)
        storage.update_project(project)
    except ValueError as exc:
        project.name = name.strip()
        project.code = code.strip()
        project.owner = owner.strip()
        project.project_type = project_type
        project.single_date = date.fromisoformat(single_date) if single_date else None
        project.start_date = date.fromisoformat(start_date) if start_date else None
        project.end_date = date.fromisoformat(end_date) if end_date else None
        project.notes = notes.strip()
        project.rest_weekdays = rest_weekdays
        project.excluded_dates = []
        project.excluded_item_line_ids = [
            item.line_id for item in project.items if item.line_id not in set(enabled_line_ids)
        ]
        return templates.TemplateResponse(
            request,
            "edit_project.html",
            _edit_context(request, project, str(exc)),
            status_code=400,
        )

    selected_date = project.active_dates[0].isoformat()
    return RedirectResponse(url=f"/projects/{project.project_id}?date_value={selected_date}", status_code=303)


@app.post("/projects/{project_id}/delete")
def delete_project(project_id: str) -> RedirectResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")
    storage.delete_project(project_id)
    return RedirectResponse(url="/", status_code=303)


@app.get("/m/projects/{project_id}", response_class=HTMLResponse)
def mobile_project_detail(request: Request, project_id: str, date_value: str | None = None) -> HTMLResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    parsed_date: date | None = None
    if date_value:
        try:
            parsed_date = date.fromisoformat(date_value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="日期参数格式不正确。") from exc

    detail_view = build_project_detail_view(ensure_project_slots(project), parsed_date)
    return templates.TemplateResponse(
        request,
        "mobile_upload.html",
        {
            "detail": detail_view,
            "desktop_href": f"/projects/{project_id}?date_value={detail_view.selected_date.isoformat()}",
            "access": _build_access_urls(request),
        },
    )


@app.get("/api/qr.svg")
def generate_qr_svg(value: str) -> Response:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
        image_factory=qrcode.image.svg.SvgPathImage,
    )
    qr.add_data(value)
    qr.make(fit=True)
    image = qr.make_image()
    buffer = BytesIO()
    image.save(buffer)
    return Response(content=buffer.getvalue(), media_type="image/svg+xml")


@app.get("/projects/{project_id}/export")
def export_project(project_id: str) -> FileResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    export_path = export_project_acceptance_workbook(ensure_project_slots(project), EXPORT_ROOT / project.project_id)
    return FileResponse(
        path=export_path,
        filename=export_path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/projects/{project_id}/photos-archive")
def export_project_photo_zip(project_id: str) -> FileResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    export_path = export_project_photo_archive(ensure_project_slots(project), EXPORT_ROOT / project.project_id)
    return FileResponse(
        path=export_path,
        filename=export_path.name,
        media_type="application/zip",
    )


@app.post("/projects/{project_id}/rest-day")
def mark_rest_day(project_id: str, date_value: str = Form(...)) -> RedirectResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    try:
        target_date = date.fromisoformat(date_value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="日期格式不正确。") from exc

    excluded_dates = set(project.excluded_dates)
    if target_date in excluded_dates:
        excluded_dates.remove(target_date)
    else:
        excluded_dates.add(target_date)

    project.excluded_dates = sorted(excluded_dates)
    try:
        project.active_dates = compute_active_dates_for_project(project)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project.slot_records = reconcile_project_slots(project, project.slot_records)
    restore_project_media(project, UPLOADS_ROOT)
    storage.update_project(project)
    next_date = target_date if target_date in project.active_dates else project.active_dates[0]
    return RedirectResponse(url=f"/projects/{project.project_id}?date_value={next_date.isoformat()}", status_code=303)


@app.post("/projects/{project_id}/slots/{slot_id}/toggle")
def toggle_slot_status(
    project_id: str,
    slot_id: str,
    date_value: str = Form(...),
    return_to: str = Form("detail"),
    return_anchor: str = Form(""),
) -> RedirectResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    ensure_project_slots(project)
    target = next((slot for slot in project.slot_records if slot.slot_id == slot_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="没有找到对应验收槽位。")

    target.status = "done" if target.status == "pending" else "pending"
    storage.update_project(project)
    return RedirectResponse(url=_redirect_target(project.project_id, date_value, return_to, return_anchor), status_code=303)


@app.post("/projects/{project_id}/slots/{slot_id}/upload")
async def upload_slot_photo(
    project_id: str,
    slot_id: str,
    date_value: str = Form(...),
    return_to: str = Form("detail"),
    return_anchor: str = Form(""),
    photo: UploadFile = File(...),
) -> RedirectResponse:
    project = storage.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="没有找到对应项目。")

    ensure_project_slots(project)
    target = next((slot for slot in project.slot_records if slot.slot_id == slot_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="没有找到对应验收槽位。")

    suffix = Path(photo.filename or "").suffix.lower()
    if suffix not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="当前仅支持 jpg、png、webp 图片。")

    upload_dir = UPLOADS_ROOT / project.project_id / target.date_value.isoformat() / slot_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    destination = upload_dir / f"capture{suffix}"
    destination.write_bytes(await photo.read())

    target.photo_path = str(destination)
    target.photo_name = photo.filename or destination.name
    target.uploaded_at = datetime.now()
    target.status = "done"
    storage.update_project(project)
    return RedirectResponse(url=_redirect_target(project.project_id, date_value, return_to, return_anchor), status_code=303)


@app.post("/api/template/preview")
async def preview_template(file: UploadFile = File(...)) -> dict:
    if not file.filename:
        raise HTTPException(status_code=400, detail="请选择验收模板文件。")
    if not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="当前只支持导入 .xlsx 文件。")

    preview = parse_acceptance_template(filename=file.filename, content=await file.read())
    return preview.model_dump(mode="json")


@app.get("/api/projects")
def get_projects() -> list[dict]:
    return [project.model_dump(mode="json") for project in storage.list_projects()]


@app.post("/api/projects")
def create_project(payload: ProjectCreateRequest) -> dict:
    try:
        active_dates = compute_active_dates(payload)
        combined_items = _combine_acceptance_items(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    summary = _project_item_summary(combined_items)
    project = ProjectRecord(
        project_id=f"PRJ-{datetime.now():%Y%m%d}-{uuid4().hex[:6].upper()}",
        name=payload.name.strip(),
        code=payload.code.strip(),
        owner=payload.owner.strip(),
        project_type=payload.project_type,
        single_date=payload.single_date,
        start_date=payload.start_date,
        end_date=payload.end_date,
        active_dates=active_dates,
        rest_weekdays=payload.rest_weekdays,
        excluded_dates=payload.excluded_dates,
        notes=payload.notes.strip(),
        template_source_filename=_project_source_label(payload.template_preview, payload.manual_items),
        item_count=summary["item_count"],
        equipment_count=summary["equipment_count"],
        personnel_count=summary["personnel_count"],
        items=combined_items,
        slot_records=[],
        created_at=datetime.now(),
    )
    project.slot_records = build_default_slots(project)
    storage.create_project(project)
    return {"ok": True, "project": project.model_dump(mode="json")}
