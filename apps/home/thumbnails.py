# apps/home/thumbnails.py
# =========================================================
# THUMBNAIL FOTO CCTV
# ---------------------------------------------------------
# Tabel Weekly menampilkan foto 80 px, tapi foto asli dari NVR berukuran penuh (ratusan KB).
# Thumbnail = salinan kecil (maks 160 px, beberapa KB) khusus untuk tabel; foto asli tetap dipakai
# saat foto diklik, di Excel, Master Location, dll.
#
# Lokasi: data_storage/thumbs/<path foto asli>, mis.
#   data_storage/screenshots/SITE/NVR/20261215/NVR_CH_1_20261215.jpg          (asli)
#   data_storage/thumbs/screenshots/SITE/NVR/20261215/NVR_CH_1_20261215.jpg   (thumbnail)
# Folder terpisah (bukan file *_thumb.jpg di sebelah foto asli) karena revisi Weekly mencari foto hari ini
# berdasarkan awalan nama file di folder foto asli.
#
# Dibuat saat foto disimpan (scan, isi manual, revisi Weekly, Update to Report). Foto lama yang belum
# punya thumbnail dibuat otomatis saat pertama kali diminta (/media_thumb/...).
# Foto asli berubah (scan ulang di hari yang sama) -> thumbnail dibuat ulang: waktu ubah (mtime)
# thumbnail selalu disamakan dengan foto aslinya, jadi beda mtime = foto asli sudah berganti.
# Ikut terhapus bersama foto aslinya (pembersihan 150 hari, hapus snapshot per tanggal).
# =========================================================
import logging
import os
import threading

from werkzeug.security import safe_join

THUMB_DIR = 'thumbs'
THUMB_SIZE = (160, 160)      # 2x lebar tampilan (80 px) supaya tetap tajam
THUMB_QUALITY = 80
NS_PER_SEC = 1_000_000_000
MEDIA_PREFIX = '/media/'
THUMB_PREFIX = '/media_thumb/'

logger = logging.getLogger(__name__)


def _clean(rel):
    return (rel or '').replace('\\', '/').lstrip('/')


def thumb_path(upload_folder, rel):
    """Path file thumbnail untuk foto rel (relatif ke upload_folder). None kalau path tidak aman."""
    return safe_join(upload_folder, THUMB_DIR, _clean(rel))


def ensure_thumbnail(upload_folder, rel):
    """Buat / perbarui thumbnail foto rel. Return path thumbnail, atau None kalau foto asli tidak ada /
    tidak bisa dibaca sebagai gambar. Tidak pernah melempar error (pemanggil: scan, upload)."""
    rel = _clean(rel)
    src = safe_join(upload_folder, rel) if rel else None
    dst = thumb_path(upload_folder, rel) if rel else None
    if not src or not dst or not os.path.isfile(src):
        return None
    tmp = f"{dst}.{threading.get_ident()}.tmp"
    try:
        src_ns = os.stat(src).st_mtime_ns
        # Dibandingkan per detik penuh: sebagian sistem file menyimpan waktu yang diset hanya sampai detik.
        if os.path.isfile(dst) and os.stat(dst).st_mtime_ns // NS_PER_SEC == src_ns // NS_PER_SEC:
            return dst
        from PIL import Image
        with Image.open(src) as im:
            im.draft('RGB', (THUMB_SIZE[0] * 2, THUMB_SIZE[1] * 2))   # JPEG: decode langsung di skala kecil (cepat)
            small = im.convert('RGB')
            small.thumbnail(THUMB_SIZE)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            small.save(tmp, 'JPEG', quality=THUMB_QUALITY, optimize=True)
        os.utime(tmp, ns=(src_ns, src_ns))
        os.replace(tmp, dst)      # file sementara per thread -> 2 permintaan bersamaan tidak saling rusak
        return dst
    except Exception as e:        # foto rusak / bukan gambar -> tabel memakai foto asli
        logger.warning(f"[THUMBNAIL] Gagal membuat thumbnail {rel}: {e}")
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return None


def delete_thumbnail(upload_folder, rel):
    """Hapus thumbnail foto rel (dipanggil saat foto aslinya dihapus)."""
    dst = thumb_path(upload_folder, rel) if _clean(rel) else None
    if dst and os.path.isfile(dst):
        try:
            os.remove(dst)
        except OSError as e:
            logger.warning(f"[THUMBNAIL] Gagal menghapus thumbnail {rel}: {e}")


def thumb_url(full_url):
    """'/media/screenshots/...jpg' -> '/media_thumb/screenshots/...jpg'. URL lain (folder static) apa adanya."""
    if full_url and full_url.startswith(MEDIA_PREFIX):
        return THUMB_PREFIX + full_url[len(MEDIA_PREFIX):]
    return full_url


def send_thumbnail(upload_folder, filename):
    """Isi route /media_thumb/<filename>: kirim thumbnail (dibuat dulu kalau belum ada);
    kalau thumbnail gagal dibuat, kirim foto aslinya."""
    from flask import abort, send_file
    src = safe_join(upload_folder, _clean(filename))
    if not src or not os.path.isfile(src):
        abort(404)
    dst = ensure_thumbnail(upload_folder, filename)
    if dst:
        return send_file(dst, mimetype='image/jpeg')
    return send_file(src)
