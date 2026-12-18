# apps/home/relay_link.py
"""Jalur ke NVR lewat Cmonitor Relay.

PC server Cmonitor tidak memakai VPN, jadi NVR site tidak bisa dihubungi langsung dari server.
Cmonitor Relay (cmonitor_relay.py) berjalan di PC yang sedang tersambung VPN. Relay hanya meneruskan
permintaan GET dari server ke NVR lalu mengembalikan jawabannya apa adanya.
Login Digest, pembacaan data, foto dan database tetap di server: relay tidak menyimpan password NVR.

Relay dipakai kalau Update Manual ditekan dari PC lain (bukan dari PC server sendiri).
Relay yang dipakai = PC yang menekan tombol (alamat IP browser-nya).
"""
import base64
import os
import socket
import sys

import requests

RELAY_DEFAULT_PORT = 5090
RELAY_EXE_NAME = 'Cmonitor_Relay.exe'

STATUS_TIMEOUT = 1.5        # cek relay (relay di LAN menjawab jauh di bawah ini)
CONNECT_TIMEOUT = 5         # server -> relay
RELAY_EXTRA_READ = 15       # relay diberi waktu sedikit lebih lama dari timeout NVR-nya sendiri

# Header antara server dan relay (nama sama persis dengan cmonitor_relay.py)
KEY_HEADER = 'X-Cmonitor-Key'                # kunci relay untuk /cmonitor-relay/...
TIMEOUT_HEADER = 'X-Cmonitor-Timeout'        # batas waktu relay menunggu NVR (detik)
RELAY_MARK_HEADER = 'X-Cmonitor-Relay'       # ada di setiap jawaban relay
RELAY_ERROR_HEADER = 'X-Cmonitor-Relay-Error'      # relay jalan, tapi NVR tidak menjawab relay
RELAY_REFUSED_HEADER = 'X-Cmonitor-Relay-Refused'  # relay menolak permintaan dari server

# Alasan GAGAL CEK di halaman Hasil Scan (dipakai scan kamera & scan HDD)
REASON_RELAY_DOWN = "Cmonitor Relay tidak menjawab (jendela Cmonitor Relay tertutup / rute ke server)"
REASON_RELAY_NVR = "Tidak ada respons dari NVR lewat Cmonitor Relay (timeout / koneksi ditolak) — cek VPN tersambung ke site ini"
REASON_RELAY_REFUSED = ("Cmonitor Relay menolak alamat NVR ini (Cmonitor Relay versi lama, atau IP NVR sama dengan "
                        "IP server / PC relay) — unduh ulang Cmonitor Relay lewat Update Manual")

# Keadaan relay untuk tombol Update Manual
STATE_DIRECT = 'direct'            # ditekan di PC server sendiri -> scan langsung seperti biasa
STATE_READY = 'ready'              # relay siap
STATE_NOT_RUNNING = 'not_running'  # relay tidak menjawab
STATE_CONFIRM = 'confirm'          # menunggu klik Izinkan di jendela relay
STATE_REJECTED = 'rejected'        # klik Tolak di jendela relay (tunggu sebentar sebelum minta lagi)
STATE_NO_KEY = 'no_key'            # config.ini belum punya kunci relay

STATE_MESSAGES = {
    STATE_NOT_RUNNING: "Cmonitor Relay di PC ini ({ip}) tidak menjawab. Buka Cmonitor Relay, lalu tekan Update Manual lagi.",
    STATE_CONFIRM: "Cmonitor Relay di PC ini belum mengizinkan server Cmonitor. Klik Izinkan di jendela Cmonitor Relay, lalu tekan Update Manual lagi.",
    STATE_REJECTED: "Server Cmonitor ditolak di jendela Cmonitor Relay. Tunggu 1 menit, lalu tekan Update Manual lagi.",
    STATE_NO_KEY: "Kunci Cmonitor Relay belum ada. Tutup aplikasi Cmonitor di PC server lalu buka lagi.",
}


class RelayError(requests.ConnectionError):
    """Cmonitor Relay tidak menjawab atau menolak permintaan server."""


class RelayRefused(RelayError):
    """Cmonitor Relay menjawab, tapi menolak meneruskan permintaan ini (mis. alamat NVR tidak diizinkan)."""


class RelayNvrError(requests.ConnectionError):
    """Cmonitor Relay menjawab, tapi NVR tidak menjawab relay (VPN mati / site lain / NVR mati)."""


class Relay:
    """Cmonitor Relay di 1 PC: alamat, port, kunci."""

    def __init__(self, ip, port, key):
        self.ip = ip
        self.port = int(port)
        self.key = key

    @property
    def base_url(self):
        return f"http://{self.ip}:{self.port}"

    @property
    def proxy_auth(self):
        token = base64.b64encode(f"cmonitor:{self.key}".encode()).decode()
        return f"Basic {token}"

    def session(self):
        s = requests.Session()
        s.trust_env = False     # jangan lewat proxy Windows / variabel HTTP_PROXY di PC server
        return s


def nvr_get(url, auth, timeout, relay=None, stream=False):
    """GET ke NVR. Tanpa relay = sama persis dengan requests.get biasa.

    Dengan relay: permintaan dikirim ke relay sebagai HTTP proxy. Tantangan Digest (401) dari NVR
    diteruskan relay apa adanya, lalu requests mengirim ulang dengan login lewat relay yang sama.
    Relay meneruskan jawaban NVR sambil dibaca: batas waktu baca berlaku per potongan data (sama seperti
    koneksi langsung), bukan untuk total waktu unduh foto. Di sini isi jawaban selalu dibaca penuh (juga
    untuk stream=True), jadi jawaban yang terputus di tengah jalan langsung menjadi RelayNvrError.
    """
    if relay is None:
        return requests.get(url, auth=auth, timeout=timeout, stream=stream)

    headers = {'Proxy-Authorization': relay.proxy_auth, TIMEOUT_HEADER: str(timeout)}
    with relay.session() as s:
        try:
            resp = s.get(url, auth=auth, headers=headers, proxies={'http': relay.base_url},
                         timeout=(CONNECT_TIMEOUT, timeout + RELAY_EXTRA_READ))
        except requests.exceptions.ChunkedEncodingError as e:
            # Relay menjawab, tapi jawaban NVR terputus di tengah jalan (relay menutup sambungan)
            raise RelayNvrError(f"Jawaban NVR terputus lewat Cmonitor Relay di {relay.ip}: {e}") from e
        except requests.RequestException as e:
            raise RelayError(f"Cmonitor Relay di {relay.ip} tidak menjawab: {e}") from e

    refused = resp.headers.get(RELAY_REFUSED_HEADER)
    if refused:
        raise RelayRefused(f"Cmonitor Relay di {relay.ip} menolak: {refused}")
    nvr_error = resp.headers.get(RELAY_ERROR_HEADER)
    if nvr_error:
        raise RelayNvrError(f"NVR tidak menjawab Cmonitor Relay di {relay.ip}: {nvr_error}")
    return resp


def no_response_reason(error, default):
    """Alasan GAGAL CEK untuk error koneksi (relay mati / NVR tidak menjawab relay / langsung)."""
    if isinstance(error, RelayNvrError):
        return REASON_RELAY_NVR
    if isinstance(error, RelayRefused):
        return REASON_RELAY_REFUSED
    if isinstance(error, RelayError):
        return REASON_RELAY_DOWN
    return default


# ---------------------------------------------------------
# PC MANA YANG MENEKAN TOMBOL
# ---------------------------------------------------------
def _own_addresses(req):
    addrs = set()
    host = (req.host or '').rsplit(':', 1)[0].strip('[]')
    if host:
        addrs.add(host)
    try:
        addrs.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    return addrs


def is_local_request(req):
    """True kalau browser-nya ada di PC server sendiri (localhost / alamat PC server)."""
    addr = req.remote_addr or ''
    if addr == '::1' or addr.startswith('127.'):
        return True
    return addr in _own_addresses(req)


# ---------------------------------------------------------
# CEK & PAIRING RELAY
# ---------------------------------------------------------
def relay_state(relay):
    """Tanya relay: ready / unpaired / pending / rejected, atau not_running kalau tidak menjawab."""
    try:
        with relay.session() as s:
            r = s.get(f"{relay.base_url}/cmonitor-relay/status", headers={KEY_HEADER: relay.key},
                      timeout=STATUS_TIMEOUT)
        if r.headers.get(RELAY_MARK_HEADER) != '1':
            return STATE_NOT_RUNNING        # ada program lain di port ini
        return str(r.json().get('state') or STATE_NOT_RUNNING)
    except (requests.RequestException, ValueError):
        return STATE_NOT_RUNNING


def request_pairing(relay, server_url):
    """Minta izin ke relay. Jendela relay menampilkan [Izinkan] / [Tolak]."""
    try:
        with relay.session() as s:
            r = s.post(f"{relay.base_url}/cmonitor-relay/pair", json={'key': relay.key, 'server_url': server_url},
                       timeout=STATUS_TIMEOUT)
        if r.headers.get(RELAY_MARK_HEADER) != '1':
            return STATE_NOT_RUNNING
        return str(r.json().get('state') or STATE_NOT_RUNNING)
    except (requests.RequestException, ValueError):
        return STATE_NOT_RUNNING


def check_for_request(req, config, server_url):
    """Keadaan relay untuk PC yang menekan Update Manual -> (state, Relay atau None).

    Relay yang belum mengizinkan server ini otomatis dimintai izin (jendela relay bertanya)."""
    if is_local_request(req):
        return STATE_DIRECT, None
    key = config.get('RELAY_KEY')
    if not key:
        return STATE_NO_KEY, None
    relay = Relay(req.remote_addr, config.get('RELAY_PORT') or RELAY_DEFAULT_PORT, key)
    state = relay_state(relay)
    if state in ('unpaired', 'pending'):
        state = request_pairing(relay, server_url)
    if state == 'pending':
        state = STATE_CONFIRM
    if state not in (STATE_READY, STATE_CONFIRM, STATE_REJECTED):
        state = STATE_NOT_RUNNING
    return state, relay


def state_message(state, ip=''):
    return STATE_MESSAGES.get(state, '').format(ip=ip)


# ---------------------------------------------------------
# FILE Cmonitor_Relay.exe UNTUK DIUNDUH DARI Cmonitor
# ---------------------------------------------------------
def relay_exe_path(config):
    """run.exe: ikut di folder _internal (run.spec). Mode python: dist/Cmonitor_Relay.exe hasil relay.spec."""
    override = config.get('RELAY_EXE_PATH')
    if override:
        return override
    if getattr(sys, 'frozen', False):
        return os.path.join(getattr(sys, '_MEIPASS', os.path.dirname(sys.executable)), RELAY_EXE_NAME)
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
    return os.path.join(root, 'dist', RELAY_EXE_NAME)
