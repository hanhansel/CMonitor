# apps/server_gate.py
# =========================================================
# GERBANG SERVER MULTI-THREAD
# ---------------------------------------------------------
# Server Cmonitor melayani beberapa permintaan sekaligus, TAPI paralel HANYA untuk MEMUAT:
#   GET / HEAD  -> halaman, foto, unduhan Excel / PDF, Live View          : paralel
#   lainnya     -> POST: Scan, Update to Report, revisi, hapus, import,
#                  simpan pengaturan, login, Export All                   : lewat 1 gerbang, satu per satu
# Permintaan yang mengubah data tetap berjalan satu per satu seperti server 1 jalur sebelumnya, jadi
# Scan / Update to Report tidak pernah berjalan dua kali bersamaan (yang berikutnya menunggu).
# =========================================================
import threading

READ_METHODS = frozenset(('GET', 'HEAD'))

# GET yang menulis ke database -> tetap lewat gerbang.
#   /auto_email_settings: membuat baris pengaturan email default saat halaman pertama kali dibuka
WRITING_GET_PATHS = frozenset(('/auto_email_settings',))

# Diset saat tombol "Matikan Server": stream Live View yang masih terbuka ikut berhenti
# (dengan server multi-thread, stream berjalan di thread sendiri dan tidak ikut mati otomatis).
STOP_STREAMS = threading.Event()


class WriteGate:
    """WSGI middleware: GET / HEAD langsung jalan (paralel), selain itu menunggu giliran di 1 kunci.
    Seluruh pekerjaan Flask (view, commit, teardown session) selesai di dalam pemanggilan app,
    jadi kunci dilepas setelah data tersimpan."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app
        self.lock = threading.Lock()

    def is_read_only(self, environ):
        method = environ.get('REQUEST_METHOD', 'GET').upper()
        return method in READ_METHODS and environ.get('PATH_INFO', '') not in WRITING_GET_PATHS

    def __call__(self, environ, start_response):
        if self.is_read_only(environ):
            return self.wsgi_app(environ, start_response)
        with self.lock:
            return self.wsgi_app(environ, start_response)
