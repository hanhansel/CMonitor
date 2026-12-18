# apps/home/weekly_export.py
# =========================================================
# EXPORT EXCEL WEEKLY CAMERA & WEEKLY HDD (per tahun)
# ---------------------------------------------------------
# - Export per Site : pilih site + 1 tahun (dropdown hanya berisi tahun yang punya data untuk site itu)
#                     -> 1 file .xlsx.
# - Export Tahun    : pilih 1 tahun atau Semua tahun -> ZIP berisi 1 file .xlsx per site.
#                     Site yang tidak punya data di tahun itu tidak dibuatkan file.
# - Kolom tanggal = tanggal report site itu saja (bukan gabungan semua site).
# Isi tiap file dibuat oleh generate_camera_excel (routes_report.py) / generate_hdd_excel (routes.py).
# =========================================================
import io
import zipfile
from datetime import date

from flask import request
from sqlalchemy import func, DateTime

from apps import db
from apps.home.models import Site, Camera
from apps.home.report_dates import day_start, _as_date

ALL_YEARS_LABEL = "Semua_Tahun"
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def year_bounds(column, year):
    """Batas [1 Jan year, 1 Jan year+1) sesuai tipe kolom (DateTime / Date)."""
    lo, hi = date(year, 1, 1), date(year + 1, 1, 1)
    if isinstance(column.type, DateTime):
        return day_start(lo), day_start(hi)
    return lo, hi


def report_years(column):
    """Tahun yang punya data di kolom tanggal ini, baru -> lama (dropdown Export Tahun).
    Tiap tahun cukup dicek ada / tidaknya 1 baris lewat index tanggal, tanpa membaca seluruh tabel."""
    lo, hi = db.session.query(func.min(column), func.max(column)).one()
    if lo is None:
        return []
    years = []
    for y in range(_as_date(hi).year, _as_date(lo).year - 1, -1):
        a, b = year_bounds(column, y)
        if db.session.query(column).filter(column >= a, column < b).first() is not None:
            years.append(y)
    return years


def report_years_by_site(model):
    """{site_id: [tahun, baru -> lama]} untuk dropdown tahun di popup Export per Site.
    model = WeeklyStatusSnapshot / HDDStatusHistory. Diambil saat popup dibuka, bukan saat halaman dimuat."""
    year = func.extract('year', model.snapshot_date)
    out = {}
    for site_id, y in db.session.query(Camera.site_id, year).join(Camera, Camera.id == model.camera_id).distinct().all():
        if y is not None:
            out.setdefault(site_id, set()).add(int(y))
    return {site_id: sorted(ys, reverse=True) for site_id, ys in out.items()}


def report_dates_for(model, camera_ids, year=None):
    """Tanggal report (lama -> baru) milik perangkat camera_ids di tahun year (None = semua tahun)."""
    if not camera_ids:
        return []
    col = model.snapshot_date
    day = func.date(col) if isinstance(col.type, DateTime) else col
    q = db.session.query(day).filter(model.camera_id.in_(camera_ids))
    if year:
        a, b = year_bounds(col, year)
        q = q.filter(col >= a, col < b)
    return sorted({_as_date(v) for (v,) in q.distinct().all() if v is not None})


def file_part(text):
    """Nama site untuk nama file: spasi -> _, karakter yang dilarang Windows dibuang."""
    cleaned = "".join(ch for ch in str(text) if ch not in '\\/:*?"<>|').strip()
    return cleaned.replace(" ", "_") or "Site"


def selected_export_year():
    """Pilihan popup Export Tahun dari URL -> (ok, year, label).
    scope=all -> (True, None, 'Semua_Tahun'); scope=year&year=2026 -> (True, 2026, '2026')."""
    if request.args.get('scope') == 'all':
        return True, None, ALL_YEARS_LABEL
    year = request.args.get('year', type=int)
    return bool(year), year, str(year) if year else ""


def xlsx_bytes(wb):
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out


def sites_zip(build_workbook, filename):
    """ZIP berisi 1 file per site. build_workbook(site) -> Workbook, atau None (site tidak ikut).
    filename(site) -> nama file di dalam ZIP. Return (BytesIO, jumlah file)."""
    out = io.BytesIO()
    count = 0
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        for site in Site.query.order_by(Site.name).all():
            wb = build_workbook(site)
            if wb is None:
                continue
            zf.writestr(filename(site), xlsx_bytes(wb).getvalue())
            count += 1
    out.seek(0)
    return out, count
