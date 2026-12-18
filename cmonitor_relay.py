"""Cmonitor Relay: jembatan antara server Cmonitor dan NVR site lewat VPN di PC ini.

Cara kerja:
- Server Cmonitor (PC server, tanpa VPN) mengirim permintaan GET ke relay ini sebagai HTTP proxy.
- Relay meneruskan permintaan itu ke NVR lewat jaringan PC ini, lalu mengembalikan jawaban NVR
  ke server apa adanya. Windows di PC ini yang memilih jalannya, sama seperti kalau Cmonitor
  berjalan di PC ini: alamat site lewat VPN (kalau tersambung), IP publik NVR lewat internet biasa.
  Login NVR (Digest), pembacaan data, foto dan database tetap di server: relay tidak menyimpan
  password NVR.

Pengaman:
- Hanya server yang sudah diizinkan (klik Izinkan) + kunci rahasia Cmonitor yang dilayani.
- Hanya GET, hanya http:// ke angka IP NVR (lokal 10.x / 172.16-31.x / 192.168.x atau IP publik),
  tidak pernah ke PC ini sendiri, ke alamat server, atau ke alamat khusus (127.x, 0.x, multicast).
- Tertutup otomatis kalau 30 menit tidak dipakai.

Jawaban NVR diteruskan ke server SAMBIL dibaca (tidak menunggu seluruh foto terunduh dulu), jadi
foto yang lambat tetap sampai selama datanya terus mengalir, sama seperti koneksi langsung.

Rute ke server: kalau rentang alamat VPN sama dengan LAN, Windows mengirim paket ke server lewat
VPN. Relay memasang 1 rute khusus (alamat server saja) lewat jaringan lokal; Windows meminta izin
admin (UAC) sekali.

Pengaturan: %APPDATA%\\Cmonitor Relay\\relay.ini   Log: %APPDATA%\\Cmonitor Relay\\relay.log
"""
import base64
import configparser
import hmac
import http.client
import ipaddress
import json
import logging
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from urllib.parse import urlsplit

APP_NAME = 'Cmonitor Relay'
VERSION = '1.0'
DEFAULT_PORT = 5090
IDLE_LIMIT = 30 * 60            # detik tanpa permintaan dari server -> relay tertutup sendiri
REJECT_HOLD = 60                # setelah Tolak: server yang sama tidak ditanyakan lagi selama ini
PENDING_TTL = 10 * 60           # permintaan izin yang tidak dijawab kedaluwarsa
MAX_BODY = 20 * 1024 * 1024     # jawaban NVR terbesar yang diteruskan (foto ~0.1-1 MB)
STREAM_CHUNK = 64 * 1024        # jawaban NVR diteruskan per potongan ini, sambil dibaca
ACCEPT_BACKLOG = 64             # antrean sambungan baru dari server (Windows menolak sambungan di luar antrean)
UPSTREAM_TIMEOUT_DEFAULT = 30
UPSTREAM_TIMEOUT_MAX = 120
CLIENT_IDLE_TIMEOUT = 120       # koneksi server yang diam selama ini ditutup
PUBLIC_PROBE = '1.1.1.1'        # hanya untuk menanyakan kartu jaringan utama (tidak ada paket terkirim)

# Header antara server dan relay (sama persis dengan apps/home/relay_link.py)
KEY_HEADER = 'X-Cmonitor-Key'
TIMEOUT_HEADER = 'X-Cmonitor-Timeout'
RELAY_MARK_HEADER = 'X-Cmonitor-Relay'
RELAY_ERROR_HEADER = 'X-Cmonitor-Relay-Error'
RELAY_REFUSED_HEADER = 'X-Cmonitor-Relay-Refused'

# Jaringan lokal: server Cmonitor harus berada di salah satu rentang ini (pairing)
ALLOWED_NETS = [ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
# Tujuan NVR yang tidak pernah diteruskan: "jaringan ini" (0.x), multicast, cadangan / broadcast (240.x ke atas)
UNUSABLE_TARGET_NETS = [ipaddress.ip_network(n) for n in ('0.0.0.0/8', '224.0.0.0/4', '240.0.0.0/4')]

# Header yang hanya berlaku untuk 1 sambungan -> tidak diteruskan
HOP_HEADERS = {'connection', 'keep-alive', 'proxy-authorization', 'proxy-authenticate', 'proxy-connection',
               'te', 'trailer', 'transfer-encoding', 'upgrade', 'host', 'content-length',
               KEY_HEADER.lower(), TIMEOUT_HEADER.lower()}

CREATE_NO_WINDOW = 0x08000000   # subprocess di Windows tanpa jendela konsol
ERROR_CANCELLED = 1223          # UAC dijawab "No"

log = logging.getLogger('cmonitor_relay')


# =================================================================
# PENGATURAN & KEADAAN RELAY
# =================================================================
def config_dir():
    base = os.environ.get('APPDATA') or os.path.expanduser('~')
    return os.path.join(base, APP_NAME)


def config_path():
    return os.environ.get('CMONITOR_RELAY_CONFIG') or os.path.join(config_dir(), 'relay.ini')


class RelayState:
    """Server yang diizinkan, permintaan izin yang menunggu, dan statistik untuk jendela relay."""

    def __init__(self, path, allow_loopback=False):
        self.path = path
        self.allow_loopback = allow_loopback      # hanya untuk pengujian (NVR palsu di 127.x)
        self.lock = threading.Lock()
        self.port = DEFAULT_PORT
        self.server_ip = ''
        self.server_url = ''
        self.key = ''
        self.local_ip = ''          # alamat PC ini yang dihubungi server (jaringan lokal)
        self.pending = None         # {'ip', 'key', 'server_url', 'local_ip', 'at'}
        self.pending_seq = 0        # naik setiap ada permintaan izin baru (jendela muncul ke depan)
        self.rejected = {}          # ip -> waktu (monotonic) sampai boleh minta izin lagi
        self.last_activity = time.monotonic()
        self.active = 0
        self.forwarded = 0
        self.failed = 0
        self.last_target = ''
        self.load()

    # ---------- file relay.ini ----------
    def load(self):
        cp = configparser.ConfigParser(interpolation=None)
        try:
            cp.read(self.path, encoding='utf-8')
        except configparser.Error as e:
            log.error(f"relay.ini tidak terbaca: {e}")
            return
        sec = cp['RELAY'] if cp.has_section('RELAY') else {}
        try:
            port = int(sec.get('port', DEFAULT_PORT))
            self.port = port if 1024 <= port <= 65535 else DEFAULT_PORT
        except ValueError:
            self.port = DEFAULT_PORT
        self.server_ip = sec.get('server_ip', '').strip()
        self.server_url = sec.get('server_url', '').strip()
        self.key = sec.get('key', '').strip()
        self.local_ip = sec.get('local_ip', '').strip()

    def save(self):
        cp = configparser.ConfigParser(interpolation=None)
        cp['RELAY'] = {'port': str(self.port), 'server_ip': self.server_ip, 'server_url': self.server_url,
                       'key': self.key, 'local_ip': self.local_ip}
        os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
        with open(self.path, 'w', encoding='utf-8') as f:
            cp.write(f)

    # ---------- keadaan ----------
    @property
    def paired(self):
        return bool(self.server_ip and self.key)

    def touch(self):
        self.last_activity = time.monotonic()

    def idle_seconds(self):
        return time.monotonic() - self.last_activity

    def key_matches(self, key):
        return bool(self.key) and hmac.compare_digest(str(key or '').encode(), self.key.encode())

    def is_server(self, ip, key):
        return self.paired and ip == self.server_ip and self.key_matches(key)

    def proxy_auth_ok(self, header):
        """Proxy-Authorization: Basic base64('cmonitor:<kunci>')"""
        scheme, _, token = str(header or '').partition(' ')
        if scheme.lower() != 'basic':
            return False
        try:
            user, _, key = base64.b64decode(token.strip(), validate=True).decode('utf-8').partition(':')
        except (ValueError, UnicodeDecodeError):
            return False
        return user == 'cmonitor' and self.key_matches(key)

    def _drop_expired(self):
        now = time.monotonic()
        self.rejected = {ip: t for ip, t in self.rejected.items() if t > now}
        if self.pending and now - self.pending['at'] > PENDING_TTL:
            self.pending = None

    def status_for(self, ip, key, local_ip=None):
        """ready / pending / rejected / unpaired untuk penanya ini."""
        with self.lock:
            self._drop_expired()
            if self.is_server(ip, key):
                self.touch()
                if local_ip and local_ip != self.local_ip and not ipaddress.ip_address(local_ip).is_loopback:
                    self.local_ip = local_ip        # alamat PC ini berubah (DHCP) -> simpan yang baru
                    self._save_quietly()
                return 'ready'
            if ip in self.rejected:
                return 'rejected'
            if self.pending and self.pending['ip'] == ip:
                return 'pending'
            return 'unpaired'

    def request_pair(self, ip, key, server_url, local_ip):
        """Server minta izin -> 'ready' (sudah diizinkan) / 'rejected' / 'pending' (jendela bertanya)."""
        with self.lock:
            self._drop_expired()
            if self.is_server(ip, key):
                self.touch()
                return 'ready'
            if ip in self.rejected:
                return 'rejected'
            if not (self.pending and self.pending['ip'] == ip and self.pending['key'] == key):
                self.pending_seq += 1
                log.info(f"Permintaan izin dari server {ip} ({server_url})")
            self.pending = {'ip': ip, 'key': key, 'server_url': server_url, 'local_ip': local_ip,
                            'at': time.monotonic()}
            self.touch()
            return 'pending'

    def approve(self):
        """Klik Izinkan: server yang meminta jadi server relay ini. Return data permintaan (atau None)."""
        with self.lock:
            p = self.pending
            if not p:
                return None
            self.pending = None
            self.server_ip, self.key, self.server_url = p['ip'], p['key'], p['server_url']
            if p.get('local_ip'):
                self.local_ip = p['local_ip']
            self.touch()
            self._save_quietly()        # gagal simpan: izin tetap berlaku sampai relay ditutup
            log.info(f"Server {self.server_ip} diizinkan")
            return p

    def reject(self):
        with self.lock:
            p = self.pending
            self.pending = None
            if p:
                self.rejected[p['ip']] = time.monotonic() + REJECT_HOLD
                log.info(f"Server {p['ip']} ditolak")

    def begin(self, target):
        with self.lock:
            self.active += 1
            self.last_target = target
            self.touch()

    def end(self, ok):
        with self.lock:
            self.active -= 1
            if ok:
                self.forwarded += 1
            else:
                self.failed += 1
            self.touch()

    def snapshot(self):
        with self.lock:
            self._drop_expired()
            return {'paired': self.paired, 'server_ip': self.server_ip, 'server_url': self.server_url,
                    'local_ip': self.local_ip, 'pending': dict(self.pending) if self.pending else None,
                    'pending_seq': self.pending_seq, 'active': self.active, 'forwarded': self.forwarded,
                    'failed': self.failed, 'last_target': self.last_target, 'idle': self.idle_seconds()}

    def _save_quietly(self):
        try:
            self.save()
        except OSError as e:
            log.error(f"relay.ini tidak bisa disimpan: {e}")


# =================================================================
# TUJUAN YANG BOLEH DITERUSKAN
# =================================================================
class Refused(Exception):
    """Permintaan ditolak relay (alasan dikirim ke server dalam header, ASCII saja)."""

    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code
        self.reason = reason


class UpstreamError(Exception):
    """NVR tidak menjawab relay."""


def own_addresses():
    """Semua alamat IPv4 PC ini (Wi-Fi, VPN, adapter lain)."""
    addrs = set()
    try:
        addrs.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    return addrs


def check_target(url, state, local_ip=None):
    """URL tujuan -> (host, port, path). Raise Refused kalau tujuan tidak boleh."""
    parts = urlsplit(url)
    if parts.scheme != 'http':
        raise Refused(403, 'only http:// is relayed')
    if '@' in parts.netloc:
        raise Refused(403, 'credentials in URL are not allowed')
    try:
        ip = ipaddress.IPv4Address(parts.hostname or '')
        port = parts.port or 80
    except ValueError:
        raise Refused(403, 'target must be an IPv4 address')
    if ip.is_loopback:
        if not state.allow_loopback:
            raise Refused(403, 'loopback target refused')
    else:
        # IP lokal maupun IP publik diteruskan: Windows di PC ini yang memilih VPN atau internet
        if any(ip in net for net in UNUSABLE_TARGET_NETS):
            raise Refused(403, 'target is not a usable NVR address')
        if str(ip) == state.server_ip:
            raise Refused(403, 'target is the Cmonitor server')
        if str(ip) in own_addresses() or str(ip) == local_ip or str(ip) == state.local_ip:
            raise Refused(403, 'target is this PC')
    path = parts.path or '/'
    if parts.query:
        path += '?' + parts.query
    return str(ip), port, path


def upstream_timeout(value):
    try:
        t = float(value)
    except (TypeError, ValueError):
        return UPSTREAM_TIMEOUT_DEFAULT
    return min(max(t, 1.0), UPSTREAM_TIMEOUT_MAX)


# =================================================================
# SERVER HTTP RELAY
# =================================================================
class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'CmonitorRelay/' + VERSION
    timeout = CLIENT_IDLE_TIMEOUT

    def setup(self):
        super().setup()
        self._upstream = {}     # (host, port) -> koneksi ke NVR (dipakai ulang untuk login Digest)

    def finish(self):
        for conn in self._upstream.values():
            conn.close()
        self._upstream.clear()
        try:
            super().finish()
        except OSError:
            pass

    @property
    def state(self):
        return self.server.state

    def log_message(self, fmt, *args):
        # Jendela tanpa konsol: tidak boleh menulis ke stderr
        log.debug("%s - %s", self.client_address[0], fmt % args)

    # ---------- kirim jawaban ----------
    def _send(self, code, body, ctype, extra=None, reason=None):
        self.send_response(code, reason)
        self.send_header(RELAY_MARK_HEADER, '1')
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), 'application/json')

    def _refuse(self, code, reason, extra=None):
        log.warning(f"Ditolak {self.command} {self.path[:120]} dari {self.client_address[0]}: {reason}")
        self.close_connection = True          # isi permintaan tidak dibaca -> sambungan ditutup
        headers = {RELAY_REFUSED_HEADER: reason}
        headers.update(extra or {})
        self._send(code, f"Cmonitor Relay: {reason}\n".encode(), 'text/plain; charset=utf-8', headers)

    def _local_ip(self):
        try:
            return self.connection.getsockname()[0]
        except OSError:
            return None

    # ---------- metode ----------
    def do_GET(self):
        if self.path.startswith(('http://', 'https://')):
            self._proxy()
        elif self.path.split('?', 1)[0] == '/cmonitor-relay/status':
            self._status()
        else:
            self._refuse(404, 'not found')

    def do_POST(self):
        if self.path == '/cmonitor-relay/pair':
            self._pair()
        else:
            self._refuse(405, 'only GET is relayed')

    def _not_allowed(self):
        self._refuse(405, 'only GET is relayed')

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_CONNECT = do_TRACE = _not_allowed

    # ---------- /cmonitor-relay/status ----------
    def _status(self):
        st = self.state.status_for(self.client_address[0], self.headers.get(KEY_HEADER), self._local_ip())
        self._json(200, {'state': st, 'version': VERSION})

    # ---------- /cmonitor-relay/pair ----------
    def _pair(self):
        client = self.client_address[0]
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = -1
        if not 0 < length <= 4096:
            self._refuse(400, 'bad pairing request')
            return
        try:
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            key = data.get('key')
            server_url = data.get('server_url')
            client_ip = ipaddress.IPv4Address(client)
        except (ValueError, AttributeError):
            self._refuse(400, 'bad pairing request')
            return
        if not (isinstance(key, str) and 16 <= len(key) <= 256 and key.isprintable() and ' ' not in key):
            self._refuse(400, 'bad pairing key')
            return
        if not (isinstance(server_url, str) and len(server_url) <= 200
                and server_url.startswith(('http://', 'https://'))):
            self._refuse(400, 'bad server url')
            return
        lan_ok = any(client_ip in net for net in ALLOWED_NETS)
        if not (lan_ok or (client_ip.is_loopback and self.state.allow_loopback)):
            self._refuse(403, 'server must be on the local network')
            return
        st = self.state.request_pair(client, key, server_url, self._local_ip())
        self._json(200 if st == 'ready' else 202, {'state': st, 'version': VERSION})

    # ---------- proxy GET ke NVR ----------
    def _proxy(self):
        client = self.client_address[0]
        if not self.state.paired or client != self.state.server_ip:
            self._refuse(403, 'not the paired Cmonitor server')
            return
        if not self.state.proxy_auth_ok(self.headers.get('Proxy-Authorization')):
            self._refuse(407, 'wrong relay key', {'Proxy-Authenticate': 'Basic realm="Cmonitor Relay"'})
            return
        if (self.headers.get('Content-Length') or '0').strip() not in ('', '0') or self.headers.get('Transfer-Encoding'):
            self._refuse(400, 'request body not allowed')
            return
        try:
            host, port, path = check_target(self.path, self.state, self._local_ip())
        except Refused as r:
            self._refuse(r.code, r.reason)
            return

        timeout = upstream_timeout(self.headers.get(TIMEOUT_HEADER))
        self.state.begin(host)
        try:
            resp = self._forward(host, port, path, timeout)
        except UpstreamError as e:
            self.state.end(ok=False)
            log.info(f"NVR {host}:{port} tidak menjawab: {e}")
            self._send(504, f"Cmonitor Relay: NVR {host} tidak menjawab ({e})\n".encode(), 'text/plain; charset=utf-8',
                       {RELAY_ERROR_HEADER: str(e)})
            return
        self.state.end(ok=self._stream_response(host, port, resp))

    def _stream_response(self, host, port, resp):
        """Teruskan jawaban NVR ke server SAMBIL dibaca, per potongan.
        Foto lewat internet site yang lambat tetap sampai selama datanya terus mengalir (batas waktu
        berlaku per potongan, sama seperti koneksi langsung), tidak dibatasi total waktu unduh.
        Kalau NVR berhenti di tengah jalan, sambungan ke server ditutup: server tahu jawabannya tidak utuh."""
        length = resp.getheader('Content-Length')
        try:
            length = int(length) if length is not None else None
        except ValueError:
            length = None
        chunked = length is None

        self.send_response(resp.status, resp.reason)
        self.send_header(RELAY_MARK_HEADER, '1')
        for k, v in resp.getheaders():
            if k.lower() not in HOP_HEADERS:
                self.send_header(k, v)
        if chunked:
            self.send_header('Transfer-Encoding', 'chunked')
        else:
            self.send_header('Content-Length', str(length))
        if self.close_connection:
            self.send_header('Connection', 'close')
        self.end_headers()

        key = (host, port)
        sent = 0
        try:
            while True:
                piece = resp.read1(STREAM_CHUNK)
                if not piece:
                    break
                sent += len(piece)
                if sent > MAX_BODY:
                    raise UpstreamError('response too large')
                if chunked:
                    self.wfile.write(b'%x\r\n%s\r\n' % (len(piece), piece))
                else:
                    self.wfile.write(piece)
            if length is not None and sent < length:
                raise UpstreamError('incomplete response')
            if chunked:
                self.wfile.write(b'0\r\n\r\n')
        except Exception as e:
            log.info(f"NVR {host}:{port}: jawaban terputus setelah {sent} byte ({_describe_error(e)})")
            self.close_connection = True        # jawaban tidak utuh -> server tidak boleh menunggu sisanya
            conn = self._upstream.pop(key, None)
            if conn is not None:
                conn.close()
            return False
        if resp.will_close:
            conn = self._upstream.pop(key, None)
            if conn is not None:
                conn.close()
        return True

    def _forward(self, host, port, path, timeout):
        """GET ke NVR -> jawaban (header sudah dibaca, isinya belum). Sambungan ke NVR dipakai ulang
        selama sambungan server tetap terbuka, sama seperti requests tanpa relay (tantangan Digest +
        kirim ulang lewat sambungan yang sama)."""
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        headers['Host'] = host if port == 80 else f"{host}:{port}"
        key = (host, port)
        for attempt in (1, 2):
            conn = self._upstream.get(key)
            reused = conn is not None
            if conn is None:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
                self._upstream[key] = conn
            else:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
            try:
                conn.request('GET', path, headers=headers)
                resp = conn.getresponse()
                declared = resp.getheader('Content-Length')
                if declared and declared.strip().isdigit() and int(declared) > MAX_BODY:
                    raise UpstreamError('response too large')
                return resp
            except Exception as e:
                conn.close()
                self._upstream.pop(key, None)
                if reused and attempt == 1 and isinstance(e, (http.client.RemoteDisconnected, ConnectionResetError,
                                                               BrokenPipeError, ConnectionAbortedError)):
                    continue        # sambungan lama sudah ditutup NVR -> coba sekali dengan sambungan baru
                raise UpstreamError(_describe_error(e)) from e
        raise UpstreamError('connection closed')


def _describe_error(e):
    if isinstance(e, UpstreamError):
        return str(e)
    if isinstance(e, TimeoutError):
        return 'timeout'
    if isinstance(e, ConnectionRefusedError):
        return 'connection refused'
    if isinstance(e, (http.client.HTTPException, ValueError)):
        return 'invalid response'
    if isinstance(e, OSError):
        return f'network error ({e.errno or type(e).__name__})'
    return type(e).__name__


class RelayServer(ThreadingHTTPServer):
    allow_reuse_address = False     # Windows + SO_REUSEADDR bisa menempati port yang sedang dipakai
    daemon_threads = True
    # Bawaan 5: server membuka banyak sambungan sekaligus saat scan, dan Windows MENOLAK sambungan
    # di luar antrean (bukan menunggu) -> foto gagal tanpa pernah sampai ke NVR
    request_queue_size = ACCEPT_BACKLOG

    def __init__(self, address, state):
        self.state = state
        super().__init__(address, RelayHandler)

    def server_bind(self):
        # Lewati socket.getfqdn() bawaan HTTPServer (bisa lambat menunggu DNS di Windows)
        socketserver.TCPServer.server_bind(self)
        self.server_name = APP_NAME
        self.server_port = self.server_address[1]


# =================================================================
# RUTE KE SERVER (WINDOWS)
# =================================================================
class RouteError(Exception):
    pass


def source_ip_for(ip):
    """Alamat PC ini yang dipakai Windows untuk menuju `ip` (UDP connect tidak mengirim paket)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 9))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def route_ok(server_ip, local_ip):
    """True kalau paket ke server lewat jaringan lokal (bukan masuk VPN).
    Benar = alamat asal sama dengan kartu jaringan utama (jalan ke internet) atau dengan alamat PC ini
    yang terakhir dihubungi server. Lewat VPN, alamat asalnya alamat VPN (bukan keduanya)."""
    if not server_ip:
        return True
    src = source_ip_for(server_ip)
    if not src:
        return False
    refs = {ip for ip in (source_ip_for(PUBLIC_PROBE), local_ip) if ip}
    return not refs or src in refs


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def plan_route(server_ip, candidates, addresses, routes):
    """Rute /32 ke server lewat kartu jaringan lokal -> (ifindex, nexthop).
    nexthop '0.0.0.0' = server satu jaringan dengan PC ini (langsung), selain itu gateway kartu tersebut."""
    server = ipaddress.IPv4Address(server_ip)
    by_ip = {str(a.get('IPAddress')): a for a in _as_list(addresses) if isinstance(a, dict)}
    entry = next((by_ip[c] for c in candidates if c and c in by_ip), None)
    if entry is None:
        raise RouteError("Alamat jaringan lokal di PC ini tidak ditemukan. Sambungkan Wi-Fi / LAN dulu.")
    ifindex = int(entry['InterfaceIndex'])
    net = ipaddress.ip_network(f"{entry['IPAddress']}/{int(entry['PrefixLength'])}", strict=False)
    if server in net:
        return ifindex, '0.0.0.0'
    gateways = [r for r in _as_list(routes) if isinstance(r, dict)
                and int(r.get('InterfaceIndex', -1)) == ifindex and r.get('NextHop') not in (None, '', '0.0.0.0')]
    if not gateways:
        raise RouteError("Gateway jaringan lokal tidak ditemukan.")
    gateways.sort(key=lambda r: int(r.get('RouteMetric') or 0))
    return ifindex, str(ipaddress.IPv4Address(gateways[0]['NextHop']))


def route_present(host_routes, ifindex, nexthop):
    return any(isinstance(r, dict) and int(r.get('InterfaceIndex', -1)) == ifindex
               and str(r.get('NextHop')) == nexthop for r in _as_list(host_routes))


def run_powershell(script, timeout):
    encoded = base64.b64encode(script.encode('utf-16-le')).decode()
    return subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=timeout, creationflags=CREATE_NO_WINDOW if sys.platform == 'win32' else 0)


def query_network(server_ip):
    dest = f"{ipaddress.IPv4Address(server_ip)}/32"
    script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
        "$a = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
        "Select-Object IPAddress, PrefixLength, InterfaceIndex, InterfaceAlias)\n"
        "$r = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
        "Select-Object InterfaceIndex, NextHop, RouteMetric)\n"
        f"$h = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '{dest}' -ErrorAction SilentlyContinue | "
        "Select-Object InterfaceIndex, NextHop)\n"
        "ConvertTo-Json -Compress -Depth 3 -InputObject @{ a = $a; r = $r; h = $h }\n"
    )
    try:
        out = run_powershell(script, timeout=60)
        return json.loads(out.stdout.strip() or '{}')
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise RouteError(f"Data jaringan Windows tidak terbaca ({type(e).__name__}).")


def apply_route(server_ip, ifindex, nexthop):
    """Pasang rute /32 (tetap ada setelah restart). Windows menampilkan UAC. Return kode keluar."""
    dest = f"{ipaddress.IPv4Address(server_ip)}/32"
    ifindex = int(ifindex)
    nexthop = str(ipaddress.IPv4Address(nexthop))
    inner = (
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n"
        f"  Remove-NetRoute -DestinationPrefix '{dest}' -Confirm:$false -ErrorAction SilentlyContinue\n"
        f"  Remove-NetRoute -DestinationPrefix '{dest}' -PolicyStore ActiveStore -Confirm:$false -ErrorAction SilentlyContinue\n"
        f"  Remove-NetRoute -DestinationPrefix '{dest}' -PolicyStore PersistentStore -Confirm:$false -ErrorAction SilentlyContinue\n"
        f"  New-NetRoute -DestinationPrefix '{dest}' -InterfaceIndex {ifindex} -NextHop '{nexthop}' -RouteMetric 1 | Out-Null\n"
        "  exit 0\n"
        "} catch { exit 1 }\n"
    )
    inner_b64 = base64.b64encode(inner.encode('utf-16-le')).decode()
    outer = (
        "try {\n"
        "  $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
        f"-ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-EncodedCommand','{inner_b64}'\n"
        "  exit $p.ExitCode\n"
        f"}} catch {{ exit {ERROR_CANCELLED} }}\n"
    )
    try:
        return run_powershell(outer, timeout=180).returncode
    except (OSError, subprocess.SubprocessError) as e:
        raise RouteError(f"PowerShell tidak bisa dijalankan ({type(e).__name__}).")


def fix_route(state):
    """Pasang rute ke server lewat jaringan lokal -> (berhasil, pesan)."""
    if sys.platform != 'win32':
        return False, "Perbaikan rute hanya untuk Windows."
    snap = state.snapshot()
    server_ip = snap['server_ip']
    if not server_ip:
        return False, "Belum terhubung ke server Cmonitor."
    try:
        info = query_network(server_ip)
        ifindex, nexthop = plan_route(server_ip, [snap['local_ip'], source_ip_for(PUBLIC_PROBE)],
                                      info.get('a'), info.get('r'))
        if route_present(info.get('h'), ifindex, nexthop):
            return True, f"Rute ke server {server_ip} sudah terpasang."
        code = apply_route(server_ip, ifindex, nexthop)
    except RouteError as e:
        log.error(f"Rute gagal: {e}")
        return False, str(e)
    if code == ERROR_CANCELLED:
        return False, "Dibatalkan: Windows tidak diizinkan mengubah rute."
    if code != 0:
        log.error(f"Rute gagal, kode {code}")
        return False, f"Rute gagal dipasang (kode {code})."
    log.info(f"Rute {server_ip}/32 dipasang: interface {ifindex}, next hop {nexthop}")
    return True, f"Rute ke server {server_ip} lewat jaringan lokal sudah dipasang."


# =================================================================
# JENDELA RELAY (TKINTER)
# =================================================================
def format_countdown(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class RelayWindow:
    REFRESH_MS = 500
    ROUTE_CHECK_EVERY = 3.0

    def __init__(self, tk, state, server):
        self.tk = tk
        self.state = state
        self.server = server
        self.closing = False
        self.seen_pending_seq = state.pending_seq
        self.route_busy = False
        self.route_result = None    # (berhasil, pesan) dari thread pemasang rute
        self.route_good = True
        self.route_checked_at = 0.0

        root = self.root = tk.Tk()
        root.title(APP_NAME)
        root.resizable(False, False)
        root.protocol('WM_DELETE_WINDOW', self.close)

        body = tk.Frame(root, padx=16, pady=12)
        body.pack(fill='both', expand=True)
        tk.Label(body, text=APP_NAME, font=('Segoe UI', 14, 'bold')).pack(anchor='w')
        tk.Label(body, text="Meneruskan permintaan NVR dari server Cmonitor lewat jaringan PC ini "
                            "(VPN untuk NVR site, internet untuk NVR ber-IP publik).",
                 font=('Segoe UI', 9), fg='#555555', wraplength=380, justify='left').pack(anchor='w', pady=(0, 8))

        self.status_var = tk.StringVar(value="")
        self.status_label = tk.Label(body, textvariable=self.status_var, font=('Segoe UI', 10, 'bold'),
                                     wraplength=380, justify='left')
        self.status_label.pack(anchor='w')
        self.info_var = tk.StringVar(value="")
        tk.Label(body, textvariable=self.info_var, font=('Segoe UI', 9), fg='#555555',
                 wraplength=380, justify='left').pack(anchor='w', pady=(2, 8))

        # Permintaan izin dari server
        self.pair_frame = tk.Frame(body, bd=1, relief='solid', padx=10, pady=8, bg='#fff8e1')
        self.pair_var = tk.StringVar(value="")
        tk.Label(self.pair_frame, textvariable=self.pair_var, bg='#fff8e1', wraplength=360,
                 justify='left').pack(anchor='w')
        pair_buttons = tk.Frame(self.pair_frame, bg='#fff8e1')
        pair_buttons.pack(anchor='e', pady=(6, 0))
        tk.Button(pair_buttons, text="Izinkan", width=10, bg='#2e7d32', fg='white',
                  command=self.approve).pack(side='left', padx=(0, 6))
        tk.Button(pair_buttons, text="Tolak", width=10, command=self.reject).pack(side='left')

        # Peringatan rute ke server lewat VPN
        self.route_frame = tk.Frame(body, bd=1, relief='solid', padx=10, pady=8, bg='#ffebee')
        tk.Label(self.route_frame, bg='#ffebee', wraplength=360, justify='left',
                 text="Paket ke server Cmonitor masuk ke VPN, jadi server tidak bisa menghubungi relay ini. "
                      "Klik tombol di bawah, lalu Yes di jendela Windows.").pack(anchor='w')
        self.route_button = tk.Button(self.route_frame, text="Perbaiki rute ke server", command=self.fix_route)
        self.route_button.pack(anchor='e', pady=(6, 0))

        self.route_msg_var = tk.StringVar(value="")
        tk.Label(body, textvariable=self.route_msg_var, font=('Segoe UI', 9), wraplength=380,
                 justify='left').pack(anchor='w')

        bottom = tk.Frame(body)
        bottom.pack(fill='x', pady=(10, 0))
        self.countdown_var = tk.StringVar(value="")
        tk.Label(bottom, textvariable=self.countdown_var, font=('Segoe UI', 8), fg='#777777').pack(side='left')
        tk.Button(bottom, text="Tutup", width=9, command=self.close).pack(side='right')
        self.open_button = tk.Button(bottom, text="Buka Cmonitor", width=9, command=self.open_cmonitor)
        self.open_button.pack(side='right', padx=(0, 6))

        self.anchor = bottom        # panel izin / rute disisipkan di atas baris tombol
        self.pair_shown = False
        self.route_shown = False
        root.after(100, self.refresh)

    # ---------- tampilan ----------
    def _show(self, frame, shown, want):
        if want and not shown:
            frame.pack(fill='x', pady=(0, 8), before=self.anchor)
        elif shown and not want:
            frame.pack_forget()
        return want

    def _bring_to_front(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes('-topmost', True)
            self.root.after(1500, lambda: self.root.attributes('-topmost', False))
            self.root.bell()
        except Exception:
            pass

    def refresh(self):
        if self.closing:
            return
        snap = self.state.snapshot()
        if self.route_result:
            self._route_done(*self.route_result)
            self.route_result = None

        # Permintaan izin
        pending = snap['pending']
        if pending:
            self.pair_var.set(f"Server Cmonitor {pending['ip']} minta izin memakai relay ini untuk membaca NVR "
                              f"lewat jaringan PC ini.\n{pending['server_url']}\n"
                              "Izinkan hanya kalau ini memang server Cmonitor Anda.")
            if snap['pending_seq'] != self.seen_pending_seq:
                self.seen_pending_seq = snap['pending_seq']
                self._bring_to_front()
        self.pair_shown = self._show(self.pair_frame, self.pair_shown, bool(pending))

        # Rute ke server (dicek berkala, tanpa admin)
        now = time.monotonic()
        if snap['paired'] and now - self.route_checked_at >= self.ROUTE_CHECK_EVERY:
            self.route_checked_at = now
            self.route_good = route_ok(snap['server_ip'], snap['local_ip'])
        want_route = snap['paired'] and not self.route_good
        self.route_shown = self._show(self.route_frame, self.route_shown, want_route)

        # Status
        if not snap['paired']:
            status, color = ("Belum terhubung ke server Cmonitor. Buka Cmonitor di browser PC ini, lalu tekan Update Manual.",
                             '#e65100')
        elif snap['active']:
            status, color = (f"Sedang meneruskan {snap['active']} permintaan ke NVR...", '#1565c0')
        elif want_route:
            status, color = ("Server Cmonitor tidak bisa menghubungi relay (rute lewat VPN).", '#c62828')
        else:
            status, color = (f"Siap. Server Cmonitor: {snap['server_ip']}", '#2e7d32')
        self.status_var.set(status)
        self.status_label.config(fg=color)

        info = f"Port {self.state.port}"
        if snap['forwarded'] or snap['failed']:
            info += f"  ·  Diteruskan: {snap['forwarded']}  ·  NVR tidak menjawab: {snap['failed']}"
        if snap['last_target']:
            info += f"  ·  Terakhir: {snap['last_target']}"
        self.info_var.set(info)
        self.open_button.config(state='normal' if snap['server_url'] else 'disabled')

        # Tutup otomatis kalau lama tidak dipakai
        left = IDLE_LIMIT - snap['idle']
        busy = snap['active'] or pending or self.route_busy
        if left <= 0 and not busy:
            log.info(f"Tertutup otomatis: {IDLE_LIMIT // 60} menit tidak dipakai")
            self.close()
            return
        self.countdown_var.set("" if busy else f"Tertutup otomatis dalam {format_countdown(left)} kalau tidak dipakai")
        self.root.after(self.REFRESH_MS, self.refresh)

    # ---------- tombol ----------
    def approve(self):
        if self.state.approve():
            self.route_msg_var.set("Server diizinkan. Memasang rute ke server: klik Yes di jendela Windows (sekali saja).")
            self.fix_route()

    def reject(self):
        self.state.reject()
        self.route_msg_var.set("Permintaan server ditolak.")

    def fix_route(self):
        if self.route_busy:
            return
        self.route_busy = True
        self.route_button.config(state='disabled')
        if not self.route_msg_var.get():
            self.route_msg_var.set("Memasang rute ke server: klik Yes di jendela Windows.")

        def work():
            try:
                ok, msg = fix_route(self.state)
            except Exception as e:      # jangan sampai jendela macet karena 1 error tak terduga
                log.exception("Rute gagal")
                ok, msg = False, f"Rute gagal dipasang ({type(e).__name__})."
            self.route_result = (ok, msg)   # diambil refresh() di thread jendela (tkinter tidak thread-safe)

        threading.Thread(target=work, daemon=True).start()

    def _route_done(self, ok, msg):
        self.route_busy = False
        self.route_button.config(state='normal')
        self.route_msg_var.set(("✔ " if ok else "✖ ") + msg)
        self.route_checked_at = 0.0         # cek ulang segera

    def open_cmonitor(self):
        url = self.state.server_url
        if url:
            webbrowser.open(url)

    def close(self):
        if self.closing:
            return
        self.closing = True
        threading.Thread(target=self.server.shutdown, daemon=True).start()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


def setup_logging():
    try:
        os.makedirs(config_dir(), exist_ok=True)
        handler = RotatingFileHandler(os.path.join(config_dir(), 'relay.log'), maxBytes=512 * 1024,
                                      backupCount=1, encoding='utf-8')
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def main():
    setup_logging()
    import tkinter as tk
    from tkinter import messagebox

    state = RelayState(config_path())
    try:
        server = RelayServer(('0.0.0.0', state.port), state)
    except OSError as e:
        log.error(f"Port {state.port} tidak bisa dipakai: {e}")
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_NAME, f"Port {state.port} sudah dipakai program lain.\n"
                                       "Mungkin Cmonitor Relay sudah terbuka (lihat taskbar).")
        root.destroy()
        return

    log.info(f"Cmonitor Relay {VERSION} berjalan di port {state.port}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    window = RelayWindow(tk, state, server)
    if state.paired and state.server_url:
        window.root.after(300, window.open_cmonitor)     # langsung buka Cmonitor di browser
    window.run()
    server.server_close()
    log.info("Cmonitor Relay ditutup")


if __name__ == '__main__':
    main()
