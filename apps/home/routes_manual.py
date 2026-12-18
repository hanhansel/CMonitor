# apps/home/routes_manual.py
# =========================================================
# ISI MANUAL untuk NVR yang tidak bisa di-scan Cmonitor
# (VPN bermasalah, NVR private yang hanya bisa dibuka lewat EZStation, NVR yang sedang error)
# ---------------------------------------------------------
# - Popup Hasil Scan, NVR Tidak Bisa Dicek -> isi status NVR + semua kameranya (foto opsional)
# - Popup Hasil Scan, HDD Gagal Cek        -> isi slot HDD (mulai kosong)
# - Halaman Weekly HDD                     -> revisi HDD kolom HARI INI
# Isian manual ditulis ke tabel yang sama dengan hasil scan (DeviceStatus / HDDStatus, is_manual=True),
# jadi Update To Report, Weekly, tiket, dan HDD Report membacanya persis seperti hasil scan.
# Online manual selalu Online biasa (bukan CTP). Scan ulang yang GAGAL di hari yang sama tidak menimpa
# isian manual; scan yang BERHASIL selalu menimpanya.
# =========================================================
import json
import logging
import re
from datetime import datetime, date

from flask import request, jsonify
from flask_login import login_required, current_user

from apps import db
from apps.home import blueprint
from apps.home.models import Camera, DeviceStatus, HDDStatus, HDDStatusHistory, ScanRun
from apps.home.routes_report import (MANUAL_STATUSES, NVR_MANUAL_STATUSES, MANUAL_DETAILS,
                                     STATUS_NOT_FOUND, revise_snapshot, _snapshot_url)
from apps.home.report_status import STATUS_UNCHECKABLE, UNCHECKABLE_LABEL, NOT_FOUND_LABEL, status_label
from apps.home.ticket_rules import evaluate_hdd_tickets

logger = logging.getLogger(__name__)

HDD_MANUAL_STATUSES = ['Normal', 'No Disk', 'Error']
HDD_UNITS = ['TB', 'GB']
MAX_HDD_SLOTS = 32
MANUAL_FIXED_LABEL = "Diisi manual"

# Pilihan dropdown (nilai database, label tampilan)
_LABELS = {STATUS_UNCHECKABLE: UNCHECKABLE_LABEL, STATUS_NOT_FOUND: NOT_FOUND_LABEL}
CAMERA_STATUS_OPTIONS = [(s, _LABELS.get(s, s)) for s in MANUAL_STATUSES]
NVR_STATUS_OPTIONS = [(s, _LABELS.get(s, s)) for s in NVR_MANUAL_STATUSES]


def _is_manual_today(ds):
    return bool(ds and ds.is_manual and ds.checked_at and ds.checked_at.date() == date.today())


# ---------------------------------------------------------
# SIMPAN STATUS MANUAL (1 perangkat)
# ---------------------------------------------------------
def save_manual_camera_status(cam, new_status, file=None, details=None):
    """Simpan status manual 1 perangkat ke status terakhir (DeviceStatus), plus kolom Weekly hari ini
    kalau Update To Report hari ini sudah dijalankan. Online manual = Online biasa (foto opsional).
    Return (snapshot_hari_ini_atau_None, tiket_dibuat, tiket_ditutup). Belum di-commit.
    Raise ValueError kalau foto gagal disimpan."""
    from apps.home.ai_report import save_snapshot_and_get_path

    ds = DeviceStatus.query.filter_by(camera_id=cam.id).first()
    if not ds:
        ds = DeviceStatus(camera_id=cam.id)
        db.session.add(ds)
    path = None
    if new_status == 'Online' and file and file.filename:
        nvr = Camera.query.filter_by(ip_address=cam.ip_address, channel=0).first()
        path = save_snapshot_and_get_path(cam, file.read(), {cam.ip_address: nvr} if nvr else {})
        if not path:
            raise ValueError(f"Foto {cam.name} gagal disimpan.")
    elif new_status == 'Online' and ds.screenshot_path and ds.checked_at and ds.checked_at.date() == date.today():
        path = ds.screenshot_path  # disimpan ulang tanpa pilih foto baru -> foto hari ini yang sudah ada tetap dipakai
    details = details or MANUAL_DETAILS.get(new_status, new_status)
    ds.status = new_status
    ds.details = details
    ds.screenshot_path = path
    ds.checked_at = datetime.now()
    ds.is_manual = True
    if new_status == 'Online':
        ds.last_online = datetime.now()

    # Sudah Update To Report hari ini? -> kolom Weekly hari ini ikut direvisi (aturan tiket sama dengan halaman Weekly)
    return revise_snapshot(cam.id, new_status, date.today(), photo_path=path, details=details)


# ---------------------------------------------------------
# SIMPAN HDD MANUAL (1 NVR)
# ---------------------------------------------------------
def _size(raw, unit):
    """'3,64' + 'TB' -> '3.64 TB' (format sama dengan hasil scan). Kosong -> '-'."""
    text = str(raw or "").strip().replace(",", ".")
    if not text:
        return "-"
    value = float(text)  # ValueError kalau bukan angka
    if value < 0:
        raise ValueError("negatif")
    return f"{value:.2f} {unit}"


def _split_size(text):
    """'3.64 TB' -> ('3.64', 'TB') untuk mengisi ulang form. Tidak dikenali -> ('', 'TB')."""
    m = re.match(r"^\s*([\d.]+)\s*(TB|GB)\s*$", str(text or ""), re.I)
    return (m.group(1), m.group(2).upper()) if m else ("", "TB")


def save_manual_hdd(nvr, slots, force_history=False):
    """Ganti data HDD terakhir NVR ini dengan isian manual.
    Riwayat HDD hari ini ikut diganti / dibuat (dan tiket HDD dievaluasi) kalau kolom HDD hari ini sudah ada
    (Update To Report hari ini sudah dijalankan), atau kalau force_history=True (revisi dari halaman Weekly HDD).
    Return (riwayat_hari_ini_diubah, tiket_dibuat, tiket_ditutup). Belum di-commit."""
    today = date.today()
    now = datetime.now()
    HDDStatus.query.filter_by(camera_id=nvr.id).delete(synchronize_session=False)
    for no, s in enumerate(slots, 1):
        db.session.add(HDDStatus(
            camera_id=nvr.id, disk_no=no, status=s['status'], capacity=s['capacity'], free_space=s['free'],
            property="-", serial_number="-", brand=s['brand'], is_manual=True, last_checked=now))

    today_hist = HDDStatusHistory.query.filter_by(camera_id=nvr.id, snapshot_date=today)
    # Kolom HDD hari ini sudah ada (Update To Report sudah dijalankan) -> isian manual langsung masuk ke kolom itu
    column_exists = HDDStatusHistory.query.filter_by(snapshot_date=today).first() is not None
    if not force_history and not column_exists:
        return False, 0, 0
    today_hist.delete(synchronize_session=False)
    for no, s in enumerate(slots, 1):
        db.session.add(HDDStatusHistory(
            camera_id=nvr.id, disk_no=no, status=s['status'], capacity_at_time=s['capacity'],
            free_space_at_time=s['free'], hdd_set_at_time=nvr.current_hdd_set, serial_number_at_time="-",
            brand_at_time=s['brand'], snapshot_date=today))
    created, closed = evaluate_hdd_tickets([nvr.id], today)
    return True, created, closed


def _read_hdd_slots(form):
    """Baca isian slot HDD dari form. Baris yang status-nya belum dipilih (dan kosong) dilewati.
    Return (slots, pesan_error); slots bisa [] kalau HDD tidak diisi sama sekali."""
    statuses = form.getlist('slot_status')
    caps, frees = form.getlist('slot_cap'), form.getlist('slot_free')
    units, brands = form.getlist('slot_unit'), form.getlist('slot_brand')
    if len(statuses) > MAX_HDD_SLOTS:
        return None, f"Maksimal {MAX_HDD_SLOTS} slot."
    pick = lambda lst, i: lst[i] if i < len(lst) else ""
    slots = []
    for i, st in enumerate(statuses):
        if not st:
            if any(str(pick(lst, i)).strip() for lst in (caps, frees, brands)):
                return None, f"Slot HDD {i + 1}: pilih statusnya dulu."
            continue  # baris HDD kosong -> tidak diisi
        if st not in HDD_MANUAL_STATUSES:
            return None, f"Slot {i + 1}: status tidak valid."
        unit = pick(units, i) if pick(units, i) in HDD_UNITS else "TB"
        try:
            cap, free = _size(pick(caps, i), unit), _size(pick(frees, i), unit)
        except ValueError:
            return None, f"Slot {i + 1}: kapasitas / sisa harus angka (contoh 3.64)."
        if st == 'No Disk':
            cap = free = "-"
        brand = pick(brands, i).strip()[:50] or None
        slots.append({'status': st, 'capacity': cap, 'free': free, 'brand': brand})
    return slots, None


# ---------------------------------------------------------
# TANDAI BARIS DI POPUP HASIL SCAN
# ---------------------------------------------------------
def _mark_run(run_id, nvr, hdd, label):
    run = ScanRun.query.get(run_id) if run_id else None
    if not run:
        return
    try:
        data = json.loads(run.result_json or "{}")
    except ValueError:
        return
    for key in ('hdd_gagal' if hdd else 'nvr_gagal', 'gagal'):
        for x in data.get(key, []):
            if str(x.get('api', '')).startswith('HDD') != hdd:
                continue
            if x.get('nvr_id') == nvr.id or (not x.get('nvr_id') and x.get('ip') == nvr.ip_address):
                x['fixed'] = label
    run.result_json = json.dumps(data, ensure_ascii=False)


# ---------------------------------------------------------
# DATA FORM "ISI MANUAL" UNTUK POPUP HASIL SCAN
# ---------------------------------------------------------
def attach_manual_forms(run, data):
    """Lengkapi baris NVR Tidak Bisa Dicek / HDD Gagal Cek dengan data form isi manual.
    Hanya untuk scan HARI INI (isian manual selalu untuk tanggal hari ini)."""
    data['can_manual'] = bool(run.started_at and run.started_at.date() == date.today())
    data['camera_status_options'] = CAMERA_STATUS_OPTIONS
    data['nvr_status_options'] = NVR_STATUS_OPTIONS
    data['hdd_status_options'] = HDD_MANUAL_STATUSES
    data['hdd_units'] = HDD_UNITS
    if not data['can_manual']:
        return

    nvr_items, hdd_items = data.get('nvr_gagal') or [], data.get('hdd_gagal') or []
    ids = {x.get('nvr_id') for x in nvr_items + hdd_items if x.get('nvr_id')}
    ips = {x.get('ip') for x in nvr_items + hdd_items if x.get('ip')}
    nvrs = Camera.query.filter(Camera.channel == 0, db.or_(Camera.id.in_(ids), Camera.ip_address.in_(ips))).all() \
        if (ids or ips) else []
    by_id = {n.id: n for n in nvrs}
    by_ip = {n.ip_address: n for n in nvrs}

    def resolve(x):
        nvr = by_id.get(x.get('nvr_id')) or by_ip.get(x.get('ip'))
        x['nvr_id'] = nvr.id if nvr else None
        return nvr

    # Kamera tiap NVR gagal: status terisi kalau sudah diisi manual hari ini, selain itu tetap "NVR Tidak Bisa Dicek"
    nvr_list = [n for n in (resolve(x) for x in nvr_items) if n]
    chans = Camera.query.filter(Camera.channel > 0, Camera.ip_address.in_([n.ip_address for n in nvr_list]))\
        .order_by(Camera.channel).all() if nvr_list else []
    ds_ids = [c.id for c in chans] + [n.id for n in nvr_list]
    ds_map = {d.camera_id: d for d in DeviceStatus.query.filter(DeviceStatus.camera_id.in_(ds_ids)).all()} if ds_ids else {}
    for x in nvr_items:
        nvr = by_id.get(x.get('nvr_id'))
        if not nvr:
            continue
        nds = ds_map.get(nvr.id)
        x['fill_nvr_status'] = nds.status if _is_manual_today(nds) and nds.status in NVR_MANUAL_STATUSES else 'Online'
        x['fill_cams'] = []
        for c in chans:
            if c.ip_address != nvr.ip_address:
                continue
            cds = ds_map.get(c.id)
            manual = _is_manual_today(cds)
            st = cds.status if manual and cds.status in MANUAL_STATUSES else STATUS_UNCHECKABLE
            photo = _snapshot_url(cds.screenshot_path) if manual and st == 'Online' and cds.screenshot_path else None
            x['fill_cams'].append({'id': c.id, 'channel': c.channel, 'name': c.name, 'status': st, 'photo_url': photo})

    # Slot HDD: KOSONG, kecuali sudah diisi manual hari ini (supaya bisa dikoreksi)
    hdd_nvrs = [n for n in (resolve(x) for x in hdd_items) if n]
    rows_by_nvr = {}
    if hdd_nvrs:
        for r in HDDStatus.query.filter(HDDStatus.camera_id.in_([n.id for n in hdd_nvrs])).order_by(HDDStatus.disk_no).all():
            rows_by_nvr.setdefault(r.camera_id, []).append(r)

    def slots_for(nvr_id):
        rows = rows_by_nvr.get(nvr_id, [])
        manual = rows and all(r.is_manual and r.last_checked and r.last_checked.date() == date.today() for r in rows)
        return [manual_slot_view(r) for r in rows] if manual else []

    # NVR yang kamera DAN HDD-nya gagal -> HDD diisi di panel NVR yang sama (1x Simpan untuk semuanya).
    # NVR yang hanya HDD-nya gagal -> form HDD sendiri di bagian HDD Gagal Cek.
    nvr_failed = {x['nvr_id'] for x in nvr_items if x.get('nvr_id')}
    hdd_failed = {x['nvr_id'] for x in hdd_items if x.get('nvr_id')}
    for x in nvr_items:
        x['fill_hdd'] = x.get('nvr_id') in hdd_failed
        x['fill_slots'] = slots_for(x.get('nvr_id')) if x['fill_hdd'] else []
    for x in hdd_items:
        x['with_nvr'] = x.get('nvr_id') in nvr_failed
        x['fill_slots'] = slots_for(x.get('nvr_id'))


def manual_slot_view(r):
    cap, unit = _split_size(r.capacity)
    free, free_unit = _split_size(r.free_space)
    return {'status': r.status if r.status in HDD_MANUAL_STATUSES else 'Normal',
            'cap': cap, 'free': free, 'unit': unit if cap else free_unit, 'brand': r.brand or ""}


# ---------------------------------------------------------
# ROUTES
# ---------------------------------------------------------
@blueprint.route('/scan_result/fill_nvr', methods=['POST'])
@login_required
def scan_fill_nvr():
    """Popup Hasil Scan: isi manual 1 NVR yang tidak bisa dicek — status NVR, semua kameranya, dan
    (kalau ikut dikirim) slot HDD-nya — disimpan SEKALIGUS dalam 1 transaksi (balas JSON).
    Semua isian dicek dulu; kalau ada yang salah, tidak ada yang disimpan."""
    if not current_user.can_edit_daily_report:
        return jsonify({'ok': False, 'message': "Akses ditolak."}), 403

    nvr = Camera.query.get(request.form.get('nvr_id', type=int) or 0)
    nvr_status = request.form.get('nvr_status')
    if not nvr or nvr.channel != 0 or nvr_status not in NVR_MANUAL_STATUSES:
        return jsonify({'ok': False, 'message': "Data tidak valid."}), 400

    channels = Camera.query.filter(Camera.ip_address == nvr.ip_address, Camera.channel > 0)\
        .order_by(Camera.channel).all()
    wanted = []
    for cam in channels:
        st = request.form.get(f'status_{cam.id}')
        if st is None:
            continue  # kamera yang tidak ada di form (mis. baru ditambahkan) tidak disentuh
        if st not in MANUAL_STATUSES:
            return jsonify({'ok': False, 'message': f"Status {cam.name} tidak valid."}), 400
        wanted.append((cam, st))

    slots = []
    if 'slot_status' in request.form:   # panel ini juga berisi HDD (HDD NVR ini ikut gagal dicek)
        slots, error = _read_hdd_slots(request.form)
        if error:
            return jsonify({'ok': False, 'message': error}), 400

    run_id = request.form.get('run_id', type=int)
    weekly = created = closed = 0
    hdd_hist = False
    try:
        snap, c, r = save_manual_camera_status(nvr, nvr_status)
        weekly, created, closed = (1 if snap else 0), c, r
        for cam, st in wanted:
            file = request.files.get(f'photo_{cam.id}')
            has_file = bool(file and file.filename)
            details = "Online (Foto manual)" if st == 'Online' and has_file else None
            snap, c, r = save_manual_camera_status(cam, st, file, details)
            weekly += 1 if snap else 0
            created += c
            closed += r
        if slots:
            hdd_hist, c, r = save_manual_hdd(nvr, slots)
            created += c
            closed += r
            _mark_run(run_id, nvr, hdd=True, label=MANUAL_FIXED_LABEL)
        _mark_run(run_id, nvr, hdd=False, label=MANUAL_FIXED_LABEL)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.exception(f"[ISI MANUAL] Gagal menyimpan {nvr.name}: {e}")
        return jsonify({'ok': False, 'message': f"Gagal menyimpan: {e}"}), 500

    # Foto yang benar-benar tersimpan per kamera -> ditampilkan lagi di popup sebagai bukti
    saved = {d.camera_id: d for d in DeviceStatus.query.filter(
        DeviceStatus.camera_id.in_([cam.id for cam, _ in wanted])).all()} if wanted else {}
    photos = {str(cam.id): (_snapshot_url(saved[cam.id].screenshot_path)
                            if cam.id in saved and saved[cam.id].status == 'Online' and saved[cam.id].screenshot_path else None)
              for cam, _ in wanted}
    logger.info(f"[ISI MANUAL] {nvr.name} ({nvr.ip_address}): NVR {nvr_status}, {len(wanted)} kamera "
                f"({', '.join(f'Ch{cam.channel}={st}' for cam, st in wanted)}), "
                f"{sum(1 for p in photos.values() if p)} foto, {len(slots)} slot HDD")
    msg = f"{nvr.name}: status NVR {status_label(nvr_status)}, {len(wanted)} kamera"
    msg += f" dan {len(slots)} slot HDD diisi manual." if slots else " diisi manual."
    msg += (" Langsung masuk ke kolom report hari ini." if weekly
            else " Belum ada kolom report hari ini: akan masuk saat Update To Report.")
    if created: msg += f" Tiket dibuat: {created}."
    if closed: msg += f" Tiket ditutup: {closed}."
    return jsonify({'ok': True, 'message': msg, 'label': MANUAL_FIXED_LABEL, 'nvr_id': nvr.id, 'hdd_saved': bool(slots),
                    'photos': photos})


@blueprint.route('/manual/hdd', methods=['POST'])
@login_required
def manual_hdd():
    """Isi manual HDD 1 NVR (balas JSON).
    source=popup  -> dari popup Hasil Scan (riwayat hari ini ikut diganti kalau sudah Update To Report)
    source=report -> revisi kolom HARI INI di halaman Weekly HDD (riwayat hari ini selalu diganti)"""
    if not current_user.can_edit_daily_report:
        return jsonify({'ok': False, 'message': "Akses ditolak."}), 403

    nvr = Camera.query.get(request.form.get('nvr_id', type=int) or 0)
    if not nvr or nvr.channel != 0:
        return jsonify({'ok': False, 'message': "NVR tidak ditemukan."}), 400
    slots, error = _read_hdd_slots(request.form)
    if error:
        return jsonify({'ok': False, 'message': error}), 400
    if not slots:
        return jsonify({'ok': False, 'message': "Isi minimal 1 slot HDD (pilih statusnya)."}), 400
    from_report = request.form.get('source') == 'report'

    try:
        hist, created, closed = save_manual_hdd(nvr, slots, force_history=from_report)
        if not from_report:
            _mark_run(request.form.get('run_id', type=int), nvr, hdd=True, label=MANUAL_FIXED_LABEL)
        db.session.commit()
        logger.info(f"[ISI MANUAL] HDD {nvr.name} ({nvr.ip_address}): {[s['status'] for s in slots]} "
                    f"({'Weekly HDD' if from_report else 'popup'})")
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'message': f"Gagal menyimpan: {e}"}), 500

    msg = f"{nvr.name}: {len(slots)} slot HDD diisi manual."
    msg += " Kolom HDD hari ini ikut diubah." if hist else " Akan masuk HDD Report saat Update To Report."
    if created: msg += " Tiket HDD dibuat."
    if closed: msg += " Tiket HDD ditutup."
    return jsonify({'ok': True, 'message': msg, 'label': MANUAL_FIXED_LABEL, 'nvr_id': nvr.id})
