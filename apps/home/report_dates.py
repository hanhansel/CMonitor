# apps/home/report_dates.py
# =========================================================
# TANGGAL REPORT (dipakai Weekly, tiket STS, Master Location & export Excel)
# =========================================================
from datetime import datetime, date, time, timedelta

from sqlalchemy import func, and_, DateTime

from apps import db


def _as_date(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


def day_start(d):
    """Jam 00:00 tanggal d."""
    return datetime.combine(d, time.min)


def on_days(column, first, last=None):
    """Filter kolom DateTime (mis. WeeklyStatusSnapshot.snapshot_date) di tanggal first s/d last (inklusif).
    Sama dengan func.date(column) BETWEEN first AND last, tapi kolomnya dibandingkan langsung
    sehingga index tanggal bisa dipakai (func.date(kolom) membuat database membaca semua baris)."""
    return and_(column >= day_start(first), column < day_start((last or first) + timedelta(days=1)))


WEEKLY_REPORT_DATES = 5   # Weekly Camera & Weekly HDD: jumlah tanggal report terakhir yang tampil


def latest_report_dates(column, n):
    """n tanggal report terakhir di seluruh database (lama -> baru), semua site digabung.
    column = WeeklyStatusSnapshot.snapshot_date (DateTime) atau HDDStatusHistory.snapshot_date (Date).
    Diambil mundur satu per satu: MAX(tanggal) yang lebih kecil dari tanggal sebelumnya. Tiap langkah cukup
    membaca ujung index tanggal, jadi tidak perlu DISTINCT seluruh tabel."""
    is_datetime = isinstance(column.type, DateTime)
    found = []
    for _ in range(n):
        q = db.session.query(func.max(column))
        if found:
            q = q.filter(column < (day_start(found[-1]) if is_datetime else found[-1]))
        d = _as_date(q.scalar())
        if d is None:
            break
        found.append(d)
    return found[::-1]
