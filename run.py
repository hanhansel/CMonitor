import os
import threading
import logging
import sys
import configparser
import webbrowser
import urllib.parse
import base64
import secrets
import socket
import json
import subprocess
import tempfile
import time
from xml.sax.saxutils import escape as xml_escape
from sys import exit
import tkinter as tk
from tkinter import messagebox
from sqlalchemy import text
import ctypes
from datetime import datetime

# =================================================================
# ENCODER & DECODER NILAI DI CONFIG.INI
# =================================================================
def encode_key(text_str):
    if not text_str: return ""
    return base64.b64encode(text_str[::-1].encode('utf-8')).decode('utf-8')

def decode_key(encoded_str):
    if not encoded_str or encoded_str == '*** TERHAPUS OLEH SISTEM ***': return ""
    try:
        return base64.b64decode(encoded_str.encode('utf-8')).decode('utf-8')[::-1]
    except:
        return encoded_str

# =================================================================
# INISIALISASI DASAR & LOGGING
# =================================================================
def get_base_path():
    if getattr(sys, 'frozen', False): return os.path.dirname(sys.executable)
    return os.path.abspath(os.path.dirname(__file__))

BASE_PATH = get_base_path()
INITIAL_CONFIG_FILE = os.path.join(BASE_PATH, "config.ini")

# =================================================================
# PORT WEB Cmonitor: config.ini [SERVER] port, diatur lewat tombol ⚙ di panel kontrol
# =================================================================
DEFAULT_PORT = 5001
PORT_MIN, PORT_MAX = 1024, 65535

def read_server_port():
    """Port web dari config.ini. Default 5001 kalau belum diisi atau isinya tidak valid."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(INITIAL_CONFIG_FILE)
    try:
        port = cp.getint('SERVER', 'port', fallback=DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT
    return port if PORT_MIN <= port <= PORT_MAX else DEFAULT_PORT

def save_server_port(port):
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(INITIAL_CONFIG_FILE)
    if not cp.has_section('SERVER'):
        cp.add_section('SERVER')
    cp.set('SERVER', 'port', str(port))
    with open(INITIAL_CONFIG_FILE, 'w') as f:
        cp.write(f)

# =================================================================
# Cmonitor RELAY: config.ini [RELAY]
#   key  = kunci rahasia server <-> Cmonitor Relay (dibuat otomatis sekali, jangan dibagikan)
#   port = port Cmonitor Relay di PC yang memakai VPN (harus sama dengan port di relay.ini PC itu)
# =================================================================
RELAY_DEFAULT_PORT = 5090

def ensure_relay_settings():
    """Kunci & port Cmonitor Relay dari config.ini; kunci dibuat kalau belum ada. Return (key, port).
    Tidak menulis apa pun kalau config.ini belum ada (setup awal belum selesai)."""
    if not os.path.exists(INITIAL_CONFIG_FILE):
        return None, RELAY_DEFAULT_PORT
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(INITIAL_CONFIG_FILE)
    changed = False
    if not cp.has_section('RELAY'):
        cp.add_section('RELAY')
        changed = True
    key = cp.get('RELAY', 'key', fallback='').strip()
    if len(key) < 16:
        key = secrets.token_urlsafe(32)
        cp.set('RELAY', 'key', key)
        changed = True
    try:
        port = cp.getint('RELAY', 'port', fallback=RELAY_DEFAULT_PORT)
    except ValueError:
        port = RELAY_DEFAULT_PORT
    if not PORT_MIN <= port <= PORT_MAX:
        port = RELAY_DEFAULT_PORT
    if not cp.has_option('RELAY', 'port'):
        cp.set('RELAY', 'port', str(port))
        changed = True
    if changed:
        with open(INITIAL_CONFIG_FILE, 'w') as f:
            cp.write(f)
        logging.info("[RELAY] Pengaturan Cmonitor Relay disimpan di config.ini [RELAY].")
    return key, port

def port_in_use(port):
    """True kalau ada program yang sudah menerima koneksi di port ini.
    Perlu dicek sendiri: server Werkzeug memakai SO_REUSEADDR, yang di Windows tetap bisa
    menempati port yang sedang dipakai program lain tanpa error."""
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.5):
            return True
    except OSError:
        return False

def lan_address():
    """Alamat IPv4 utama PC ini untuk membuka Cmonitor dari PC lain (None kalau tidak terdeteksi).
    Hanya 1 alamat: alamat lain di PC ini (Mobile Hotspot, adapter virtual WSL / Hyper-V) tidak dipakai PC lain."""
    def usable(ip):
        return not ip.startswith(('127.', '169.254.', '0.'))

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # UDP connect tidak mengirim paket: hanya menanyakan kartu jaringan mana yang dipakai Windows
        s.connect(('10.255.255.255', 1))
        ip = s.getsockname()[0]
        if usable(ip):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    # Cadangan (PC tanpa rute jaringan keluar): alamat pertama dari nama PC ini
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if usable(info[4][0]):
                return info[4][0]
    except OSError:
        pass
    return None

# =================================================================
# SERVER OTOMATIS: server Cmonitor menyala sendiri saat PC menyala, tanpa login Windows
#   - Diaktifkan lewat centang di ⚙ (Pengaturan Server) -> Task Scheduler "Cmonitor Server":
#     saat PC menyala, run.exe --background dijalankan sebagai akun SYSTEM, tanpa jendela.
#   - Panel kontrol mengenali server ini lewat file di app_logs:
#       server_otomatis.lock : dikunci selama server otomatis berjalan (lepas sendiri kalau prosesnya berhenti)
#       server_otomatis.json : keadaan terakhir (starting / running / stopped / failed), port, file log
#       server_otomatis.stop : dibuat panel untuk minta server otomatis berhenti dengan aman
# =================================================================
BACKGROUND_ARG = '--background'
AUTOSTART_TASK = 'Cmonitor Server'
AUTOSTART_DELAY = 'PT30S'       # jeda setelah Windows menyala sebelum server otomatis dijalankan
DB_WAIT_SECONDS = 180           # server otomatis menunggu PostgreSQL siap selama ini
BG_STOP_GRACE = 20              # detik menunggu server otomatis berhenti sendiri sebelum dihentikan paksa
BG_DIR = os.path.join(BASE_PATH, 'app_logs')
BG_LOCK_FILE = os.path.join(BG_DIR, 'server_otomatis.lock')
BG_STATUS_FILE = os.path.join(BG_DIR, 'server_otomatis.json')
BG_STOP_FILE = os.path.join(BG_DIR, 'server_otomatis.stop')
CREATE_NO_WINDOW = 0x08000000   # subprocess di Windows tanpa jendela konsol


class ServerLock:
    """Kunci file antar-proses, dipegang server otomatis selama berjalan.
    Windows melepas kunci ini sendiri kalau prosesnya berhenti (juga kalau dihentikan paksa)."""

    def __init__(self, path):
        self.path = path
        self.fh = None

    def acquire(self):
        """True kalau kunci didapat; False kalau proses lain memegangnya."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fh = open(self.path, 'a+')
        try:
            fh.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self):
        if self.fh is None:
            return
        try:
            self.fh.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.fh.close()
        self.fh = None


def background_running():
    """True kalau server otomatis (run.exe --background) sedang berjalan di PC ini."""
    lock = ServerLock(BG_LOCK_FILE)
    try:
        if not lock.acquire():
            return True
    except OSError:
        return False
    lock.release()
    return False


def remove_file(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.warning(f"[OTOMATIS] File {path} tidak bisa dihapus: {e}")


def write_bg_status(**status):
    """Keadaan server otomatis untuk panel kontrol (ditulis utuh sekaligus, tidak pernah setengah)."""
    status['time'] = time.time()
    tmp = BG_STATUS_FILE + '.tmp'
    try:
        os.makedirs(BG_DIR, exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(status, f)
    except OSError as e:
        logging.warning(f"[OTOMATIS] Status server otomatis tidak bisa ditulis: {e}")
        return
    # Windows tidak bisa mengganti file yang sedang dibaca panel kontrol: coba lagi sebentar
    for attempt in range(10):
        try:
            os.replace(tmp, BG_STATUS_FILE)
            return
        except OSError as e:
            if attempt == 9:
                logging.warning(f"[OTOMATIS] Status server otomatis tidak bisa ditulis: {e}")
            else:
                time.sleep(0.05)


def read_bg_status():
    try:
        with open(BG_STATUS_FILE, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def request_background_stop():
    """Minta server otomatis berhenti dengan aman (dicek server otomatis setiap detik)."""
    os.makedirs(BG_DIR, exist_ok=True)
    with open(BG_STOP_FILE, 'w') as f:
        f.write(str(time.time()))


def run_schtasks(*args, timeout=30):
    """schtasks.exe tanpa jendela konsol -> (kode keluar, pesan). Panel kontrol sudah Administrator."""
    if os.name == 'nt':
        exe = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'schtasks.exe')
    else:
        exe = 'schtasks'
    try:
        r = subprocess.run([exe, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)
    raw = (r.stdout or b'') + (r.stderr or b'')
    try:
        out = raw.decode('oem', errors='replace')       # bahasa / code page konsol Windows
    except LookupError:
        out = raw.decode('utf-8', errors='replace')
    return r.returncode, out.strip()


def background_command():
    """(program, argumen) yang dijalankan Task Scheduler untuk server otomatis."""
    if getattr(sys, 'frozen', False):
        return sys.executable, BACKGROUND_ARG
    return sys.executable, f'"{os.path.abspath(__file__)}" {BACKGROUND_ARG}'


def autostart_task_xml():
    """Definisi task: saat PC menyala, akun SYSTEM (tanpa login), tanpa batas waktu, tidak dobel."""
    program, arguments = background_command()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Cmonitor: menyalakan server Cmonitor saat PC menyala, tanpa login Windows. Diatur lewat Pengaturan Server di panel kontrol Cmonitor.</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>{AUTOSTART_DELAY}</Delay>
    </BootTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(program)}</Command>
      <Arguments>{xml_escape(arguments)}</Arguments>
      <WorkingDirectory>{xml_escape(BASE_PATH)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def autostart_enabled():
    """True kalau task Server Otomatis ada di Task Scheduler."""
    return run_schtasks('/Query', '/TN', AUTOSTART_TASK)[0] == 0


def enable_autostart():
    """Buat / perbarui task Server Otomatis. Return None kalau berhasil, atau pesan error."""
    fd, xml_path = tempfile.mkstemp(prefix='cmonitor_task_', suffix='.xml')
    os.close(fd)
    try:
        with open(xml_path, 'w', encoding='utf-16') as f:     # schtasks /XML membaca UTF-16
            f.write(autostart_task_xml())
        code, out = run_schtasks('/Create', '/TN', AUTOSTART_TASK, '/XML', xml_path, '/F')
    finally:
        remove_file(xml_path)
    return None if code == 0 else (out or f"schtasks keluar dengan kode {code}")


def disable_autostart():
    """Hapus task Server Otomatis. Return None kalau berhasil, atau pesan error."""
    code, out = run_schtasks('/Delete', '/TN', AUTOSTART_TASK, '/F')
    return None if code == 0 else (out or f"schtasks keluar dengan kode {code}")


def start_background_task():
    """Jalankan server otomatis sekarang (tombol Nyalakan Server). Return None atau pesan error."""
    code, out = run_schtasks('/Run', '/TN', AUTOSTART_TASK)
    return None if code == 0 else (out or f"schtasks keluar dengan kode {code}")


def end_background_task():
    """Hentikan paksa server otomatis (kalau tidak berhenti sendiri setelah diminta)."""
    return run_schtasks('/End', '/TN', AUTOSTART_TASK)

try:
    myappid = 'cmonitor.controller.1.0'
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
except Exception: pass

current_file_handler = None
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

formatter = logging.Formatter("[%(levelname)s] %(message)s")
if sys.stdout is not None:
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    if not root_logger.handlers:
        root_logger.addHandler(stream_handler)

BULAN_INDO = ["Januari", "Februari", "Maret", "April", "Mei", "Juni",
              "Juli", "Agustus", "September", "Oktober", "November", "Desember"]

def open_session_log(suffix=""):
    """File log baru untuk 1 sesi server: app_logs/<Bulan>/<tgl_jam><suffix>.log. Return path-nya."""
    global current_file_handler
    now = datetime.now()
    time_format = now.strftime('%d-%m-%y_%H-%M-%S')
    log_dir = os.path.join(BASE_PATH, "app_logs", BULAN_INDO[now.month - 1])
    os.makedirs(log_dir, exist_ok=True)
    new_log_path = os.path.join(log_dir, f"{time_format}{suffix}.log")

    # Hapus ikatan file log sebelumnya (server bisa dimatikan & dinyalakan berulang kali)
    if current_file_handler:
        root_logger.removeHandler(current_file_handler)
        current_file_handler.close()

    current_file_handler = logging.FileHandler(new_log_path, encoding='utf-8')
    # Format khusus file log (lebih detail dari GUI)
    current_file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    root_logger.addHandler(current_file_handler)
    logging.info(f"=========== SESSION STARTED: {time_format} WIB ===========")
    return new_log_path

# =================================================================
# TEMA WARNA CONTROLLER (biru - putih)
# =================================================================
UI_BG = "#FFFFFF"          # latar
UI_BLUE = "#1565C0"        # tombol utama / judul
UI_BLUE_DARK = "#0D47A1"   # tombol utama saat ditekan
UI_BLUE_LIGHT = "#E3F2FD"  # tombol sekunder
UI_TEXT = "#0D2A4A"        # teks
UI_MUTED = "#5F6B7A"       # teks redup
UI_FONT = "Segoe UI"

def apply_theme(win):
    win.configure(bg=UI_BG)
    win.option_add("*Label.Background", UI_BG)
    win.option_add("*Label.Foreground", UI_TEXT)
    win.option_add("*Frame.Background", UI_BG)
    win.option_add("*Font", (UI_FONT, 9))

def themed_button(parent, text, command, primary=True, width=16):
    """Tombol datar: utama = biru solid, sekunder = biru muda dengan teks biru."""
    if primary:
        colors = dict(bg=UI_BLUE, fg="white", activebackground=UI_BLUE_DARK, activeforeground="white", disabledforeground="#8FB3E8")
    else:
        colors = dict(bg=UI_BLUE_LIGHT, fg=UI_BLUE, activebackground="#BBDEFB", activeforeground=UI_BLUE_DARK, disabledforeground="#9DB7D5")
    return tk.Button(parent, text=text, command=command, width=width, relief="flat", bd=0, cursor="hand2",
                     font=(UI_FONT, 9, "bold"), padx=6, pady=5, **colors)

# =================================================================
# SETUP AWAL (JENDELA PERTAMA KALI)
# =================================================================
def setup_first_admin():
    if os.path.exists(INITIAL_CONFIG_FILE): return

    win = tk.Tk()
    win.title("Setup Awal Cmonitor (Secure)")
    win.geometry("400x400")
    win.resizable(False, False)
    apply_theme(win)
    
    tk.Label(win, text="1. Akun Super Admin Web:", font=(UI_FONT, 10, "bold"), fg=UI_BLUE).pack(pady=(10, 2))
    tk.Label(win, text="Username:").pack(); ent_u = tk.Entry(win, width=30); ent_u.pack(pady=2)
    tk.Label(win, text="Email:").pack(); ent_e = tk.Entry(win, width=30); ent_e.pack(pady=2)
    tk.Label(win, text="Password Web:").pack(); ent_p = tk.Entry(win, width=30, show="*"); ent_p.pack(pady=2)

    tk.Label(win, text="2. Koneksi PostgreSQL:", font=(UI_FONT, 10, "bold"), fg=UI_BLUE).pack(pady=(15, 2))
    tk.Label(win, text="Password PostgreSQL:").pack(); ent_db_p = tk.Entry(win, width=30, show="*"); ent_db_p.pack(pady=2)

    def save_admin():
        u = str(ent_u.get().strip()); e = str(ent_e.get().strip())
        p = str(ent_p.get().strip()); db_p = str(ent_db_p.get().strip())
        
        if not u or not p or not e or not db_p:
            messagebox.showerror("Error", "Semua kolom wajib diisi!")
            return
            
        config = configparser.ConfigParser()
        config['DATABASE'] = {'db_host': 'localhost', 'db_user': 'postgres', 'db_pass': encode_key(db_p), 'db_name': 'cmonitor_db'}
        config['CREDENTIALS'] = {'USERNAME': u, 'EMAIL': e, 'PASSWORD': encode_key(p)}
        
        with open(INITIAL_CONFIG_FILE, 'w') as configfile: config.write(configfile)
        messagebox.showinfo("Sukses", "Data diamankan dan disimpan! Memulai Engine...")
        win.destroy() 

    themed_button(win, "Simpan Konfigurasi", save_admin, width=20).pack(pady=15)
    win.eval('tk::PlaceWindow . center')
    win.mainloop()

# =================================================================
# PANEL KONTROL SERVER
# =================================================================

from werkzeug.serving import make_server


def rotate_session_key(app):
    """Kunci cookie login baru setiap server dinyalakan: semua sesi lama tidak berlaku -> wajib login lagi.
    (Matikan/Nyalakan Server di controller hanya mengganti thread web; proses & app-nya tetap sama.)"""
    if os.getenv('SECRET_KEY'):
        return                      # kunci tetap dari environment -> sengaja tidak diganti
    app.config['SECRET_KEY'] = secrets.token_hex(32)
    logging.info("[SECURE] Kunci sesi baru dibuat: semua user perlu login ulang.")


class FlaskServerThread(threading.Thread):
    def __init__(self, app, port=DEFAULT_PORT):
        threading.Thread.__init__(self)
        # make_server agar bisa dimatikan via perintah.
        # threaded=True: tiap permintaan di thread sendiri. Paralel hanya untuk memuat (GET);
        # permintaan yang mengubah data tetap satu per satu lewat WriteGate (apps/server_gate.py).
        from apps.server_gate import STOP_STREAMS
        STOP_STREAMS.clear()
        self.server = make_server('0.0.0.0', port, app, threaded=True)
        self.daemon = True

    def run(self):
        self.server.serve_forever()

    def shutdown(self):
        from apps.server_gate import STOP_STREAMS
        STOP_STREAMS.set()   # Live View yang masih terbuka ikut berhenti
        self.server.shutdown()
        self.server.server_close()   # lepaskan port: bisa langsung dinyalakan lagi atau diganti

class TkinterLogger(logging.Handler):
    def __init__(self, text_widget):
        super().__init__()
        self.text_widget = text_widget
    def emit(self, record):
        msg = self.format(record)
        def append():
            self.text_widget.configure(state='normal')
            self.text_widget.insert(tk.END, msg + '\n')
            self.text_widget.see(tk.END)
            self.text_widget.configure(state='disabled')
        self.text_widget.after(0, append)

def start_controller_gui(app):
    ctrl = tk.Tk()
    ctrl.title("Cmonitor Server Controller")
    ctrl.geometry("550x580")
    ctrl.resizable(False, False)
    apply_theme(ctrl)
    
    tk.Label(ctrl, text="Cmonitor - Panel Kontrol", font=(UI_FONT, 14, "bold"), fg=UI_BLUE).pack(pady=(12,4))
    status_label = tk.Label(ctrl, text="● Server Mati", fg=UI_MUTED, font=(UI_FONT, 10, "bold"))
    status_label.pack(pady=2)

    server_thread = None
    active_port = None   # port server yang sedang berjalan

    # Server otomatis = proses lain (run.exe --background dari Task Scheduler), lihat run_background()
    bg = {'running': False, 'busy': False, 'port': None, 'state': None}
    autostart = {'on': autostart_enabled()}   # task Server Otomatis ada -> Nyalakan Server lewat task itu

    def panel_server_running():
        return server_thread is not None and server_thread.is_alive()

    def server_running():
        """Server menyala di panel ini, atau server otomatis berjalan / sedang dinyalakan / dimatikan."""
        return panel_server_running() or bg['running'] or bg['busy']

    def start_server():
        nonlocal server_thread, active_port
        if bg['running'] or bg['busy']:
            return
        if autostart['on'] and not panel_server_running():
            start_background_server()
            return
        if server_thread is None or not server_thread.is_alive():
            open_session_log()

            port = read_server_port()
            fix_hint = "Tutup program itu, atau ganti port lewat tombol ⚙ (Pengaturan) di kanan atas."
            if port_in_use(port):
                logging.error(f"[SYSTEM] Server tidak dinyalakan: port {port} sedang dipakai program lain.")
                messagebox.showerror("Port Sedang Dipakai", f"Port {port} sedang dipakai program lain.\n\n{fix_hint}")
                return
            try:
                server_thread = FlaskServerThread(app, port)
            except (OSError, SystemExit) as e:
                # Werkzeug memanggil sys.exit(1) kalau port gagal dipakai: ditangkap supaya panel tidak ikut tertutup
                server_thread = None
                detail = str(e) if isinstance(e, OSError) else "sedang dipakai atau diblokir Windows"
                logging.error(f"[SYSTEM] Server tidak bisa dinyalakan di port {port}: {detail}")
                messagebox.showerror("Server Gagal Dinyalakan", f"Port {port} tidak bisa dipakai ({detail}).\n\n{fix_hint}")
                return
            rotate_session_key(app)
            server_thread.start()
            active_port = port
            status_label.config(text=f"● Server Berjalan (port {port})", fg=UI_BLUE)
            btn_start.config(state="disabled")
            btn_stop.config(state="normal")
            logging.info(f"[SYSTEM] Server Flask berhasil dihidupkan pada Port {port}.")
            ip = lan_address()
            if ip:
                logging.info(f"[SYSTEM] Alamat dari PC lain: http://{ip}:{port}")

    def stop_server():
        nonlocal server_thread, active_port
        if bg['running'] and not bg['busy']:
            stop_background_server()
            return
        if server_thread is not None and server_thread.is_alive():
            logging.info("[SYSTEM] Mematikan Server Flask secara aman...")
            server_thread.shutdown()
            server_thread.join() # Tunggu sampai thread benar-benar mati
            status_label.config(text="● Server Mati", fg=UI_MUTED)
            btn_start.config(state="normal")
            btn_stop.config(state="disabled")
            logging.info("[SYSTEM] Server Flask telah dimatikan. GUI tetap menyala.")
            server_thread = None
            active_port = None

    # ---------------- Server otomatis (proses run.exe --background) ----------------
    def show_server_off():
        bg.update(running=False, port=None, state=None)
        status_label.config(text="● Server Mati", fg=UI_MUTED)
        btn_start.config(state="normal")
        btn_stop.config(state="disabled")

    def show_background(st):
        """Tampilkan server otomatis yang sedang berjalan (atau masih menunggu database)."""
        bg.update(running=True, port=st.get('port') or read_server_port(), state=st.get('state'))
        if st.get('state') == 'starting':
            status_label.config(text="● Server otomatis sedang menyala (menunggu database)...", fg=UI_BLUE)
        else:
            status_label.config(text=f"● Server Berjalan otomatis (port {bg['port']})", fg=UI_BLUE)
        btn_start.config(state="disabled")
        btn_stop.config(state="normal")
        follow_log(st.get('log'))

    def start_background_server():
        requested = time.time()
        error = start_background_task()
        if error:
            logging.error(f"[OTOMATIS] Task Scheduler '{AUTOSTART_TASK}' tidak bisa dijalankan: {error}")
            messagebox.showerror("Server Gagal Dinyalakan",
                                 f"Server otomatis (Task Scheduler '{AUTOSTART_TASK}') tidak bisa dijalankan:\n\n{error}")
            return
        bg['busy'] = True
        status_label.config(text="● Menyalakan server otomatis...", fg=UI_BLUE)
        btn_start.config(state="disabled")
        btn_stop.config(state="disabled")
        logging.info("[OTOMATIS] Menyalakan server di latar belakang (menutup panel tidak mematikannya)...")

        def poll():
            st = read_bg_status()
            # Hanya status dari proses yang dinyalakan SETELAH tombol ini (jam PC yang sama)
            fresh = st.get('started', 0) >= requested
            if fresh:
                follow_log(st.get('log'))
            state = st.get('state') if fresh else None
            if state == 'running':
                bg['busy'] = False
                show_background(st)
            elif state in ('failed', 'stopped'):
                bg['busy'] = False
                show_server_off()
                messagebox.showerror("Server Gagal Dinyalakan",
                                     st.get('message') or "Server otomatis berhenti. Lihat Console Log.")
            elif time.time() - requested > DB_WAIT_SECONDS + 60:
                bg['busy'] = False
                if background_running():
                    show_background(st if fresh else {})
                else:
                    show_server_off()
                    messagebox.showerror("Server Gagal Dinyalakan",
                                         f"Server otomatis tidak memberi kabar. Cek task '{AUTOSTART_TASK}' "
                                         "di Task Scheduler Windows.")
            else:
                ctrl.after(1000, poll)
        ctrl.after(1000, poll)

    def stop_background_server():
        bg['busy'] = True
        status_label.config(text="● Mematikan server otomatis...", fg=UI_MUTED)
        btn_start.config(state="disabled")
        btn_stop.config(state="disabled")
        logging.info("[OTOMATIS] Mematikan server otomatis secara aman...")
        try:
            request_background_stop()
        except OSError as e:
            logging.warning(f"[OTOMATIS] Permintaan berhenti tidak bisa ditulis ({e}): server dihentikan paksa.")
            end_background_task()
        requested = time.time()
        forced = {'done': False}

        def poll():
            if not background_running():
                bg['busy'] = False
                show_server_off()
                logging.info("[OTOMATIS] Server otomatis telah dimatikan. Server menyala lagi saat PC menyala "
                             "berikutnya, atau lewat 'Nyalakan Server'.")
                return
            waited = time.time() - requested
            if waited > BG_STOP_GRACE and not forced['done']:
                forced['done'] = True
                logging.warning("[OTOMATIS] Server otomatis tidak berhenti sendiri: dihentikan paksa lewat Task Scheduler.")
                end_background_task()
            if waited > BG_STOP_GRACE + 15:
                bg['busy'] = False
                show_background(read_bg_status())
                messagebox.showerror("Gagal Mematikan Server",
                                     "Server otomatis masih berjalan. Coba 'Matikan Server' lagi, atau restart PC.")
                return
            ctrl.after(500, poll)
        ctrl.after(500, poll)

    # Log server otomatis (ditulis proses lain) ikut tampil di Console Log
    log_tail = {'path': None, 'pos': 0}

    def append_console(text_value):
        log_text.configure(state='normal')
        log_text.insert(tk.END, text_value)
        log_text.see(tk.END)
        log_text.configure(state='disabled')

    def follow_log(path):
        if not path or path == log_tail['path']:
            return
        try:
            with open(path, 'rb') as f:
                data = f.read()
        except OSError:
            return
        log_tail.update(path=path, pos=len(data))
        lines = data.decode('utf-8', errors='replace').splitlines(keepends=True)
        append_console(f"----- Log server otomatis: {os.path.basename(path)} -----\n" + "".join(lines[-20:]))

    def pump_log():
        if not log_tail['path']:
            return
        try:
            with open(log_tail['path'], 'rb') as f:
                f.seek(log_tail['pos'])
                data = f.read()
        except OSError:
            return
        cut = data.rfind(b'\n') + 1          # hanya baris yang sudah lengkap
        if cut:
            log_tail['pos'] += cut
            append_console(data[:cut].decode('utf-8', errors='replace'))

    def watch_background():
        """Cek berkala: server otomatis dinyalakan Windows / berhenti sendiri saat panel terbuka."""
        if not bg['busy'] and not panel_server_running():
            if background_running():
                st = read_bg_status()
                if not bg['running'] or st.get('state') != bg['state']:
                    show_background(st)
            elif bg['running']:
                st = read_bg_status()
                show_server_off()
                logging.warning(f"[OTOMATIS] Server otomatis berhenti. {st.get('message') or ''}".strip())
        pump_log()
        ctrl.after(3000, watch_background)

    def open_browser():
        if panel_server_running():
            port = active_port
        elif bg['running']:
            port = bg['port']
        else:
            port = read_server_port()
        webbrowser.open(f"http://localhost:{port}")

    def open_settings():
        """Jendela Pengaturan Server: port web + alamat untuk dibuka dari PC lain."""
        running = server_running()
        win = tk.Toplevel(ctrl)
        win.title("Pengaturan Server")
        win.resizable(False, False)
        win.configure(bg=UI_BG)
        win.transient(ctrl)

        tk.Label(win, text="Pengaturan Server", font=(UI_FONT, 12, "bold"), fg=UI_BLUE).pack(padx=20, pady=(14, 8), anchor="w")
        row = tk.Frame(win)
        row.pack(padx=20, anchor="w")
        tk.Label(row, text="Port web Cmonitor:").pack(side="left")
        port_var = tk.StringVar(value=str(active_port or bg['port'] or read_server_port()))
        ent_port = tk.Entry(row, textvariable=port_var, width=8, justify="center")
        ent_port.pack(side="left", padx=6)
        tk.Label(row, text=f"({PORT_MIN} - {PORT_MAX}, default {DEFAULT_PORT})", fg=UI_MUTED).pack(side="left")

        tk.Label(win, text="Alamat untuk membuka Cmonitor dari PC lain:", font=(UI_FONT, 9, "bold")).pack(padx=20, pady=(12, 2), anchor="w")
        lbl_addr = tk.Label(win, text="", justify="left", font=("Consolas", 10))
        lbl_addr.pack(padx=30, anchor="w")
        ip = lan_address()

        def refresh_addresses(*_):
            port_text = port_var.get().strip() or "?"
            lbl_addr.config(text=f"http://{ip}:{port_text}" if ip else "(alamat jaringan PC ini tidak terdeteksi)")
        port_var.trace_add("write", refresh_addresses)
        refresh_addresses()

        # Server otomatis: Task Scheduler "Cmonitor Server" (saat PC menyala, akun SYSTEM, tanpa login)
        auto_var = tk.BooleanVar(value=autostart['on'])
        chk_auto = tk.Checkbutton(win, text="Nyalakan server otomatis saat PC menyala (tanpa perlu login Windows)",
                                  variable=auto_var, bg=UI_BG, fg=UI_TEXT, activebackground=UI_BG,
                                  font=(UI_FONT, 9, "bold"), wraplength=380, justify="left", anchor="w")
        chk_auto.pack(padx=16, pady=(12, 0), anchor="w")
        tk.Label(win, text="Server berjalan di latar belakang: menutup panel ini tidak mematikannya. "
                           "Nyalakan / Matikan Server, Backup dan Restore tetap lewat panel ini.",
                 fg=UI_MUTED, wraplength=380, justify="left").pack(padx=20, anchor="w")

        if running:
            note, note_color = ("Server sedang menyala: matikan server dulu untuk mengganti port "
                                "atau server otomatis."), "#C62828"
        else:
            note, note_color = "Port baru dipakai saat server dinyalakan.", UI_MUTED
        tk.Label(win, text=note, fg=note_color, wraplength=380, justify="left").pack(padx=20, pady=(12, 0), anchor="w")
        tk.Label(win, text="Kalau PC lain tidak bisa membuka alamat di atas, izinkan run.exe di "
                           "Windows Firewall (Private network).",
                 fg=UI_MUTED, wraplength=380, justify="left").pack(padx=20, pady=(6, 0), anchor="w")

        def save():
            raw = port_var.get().strip()
            if not raw.isdigit() or not PORT_MIN <= int(raw) <= PORT_MAX:
                messagebox.showerror("Port Tidak Valid", f"Isi port dengan angka {PORT_MIN} sampai {PORT_MAX}.", parent=win)
                return
            port = int(raw)
            old_port = read_server_port()
            if port != old_port and port_in_use(port):
                if not messagebox.askyesno("Port Sedang Dipakai",
                                           f"Port {port} sedang dipakai program lain di PC ini.\n"
                                           "Server tidak bisa dinyalakan di port ini selama program itu masih berjalan.\n\n"
                                           "Tetap simpan?", icon="warning", parent=win):
                    return
            try:
                save_server_port(port)
            except OSError as e:
                messagebox.showerror("Gagal Menyimpan", f"config.ini tidak bisa ditulis:\n{e}", parent=win)
                return
            if port != old_port:
                logging.info(f"[SYSTEM] Port web diganti dari {old_port} menjadi {port}.")

            want_auto = bool(auto_var.get())
            if want_auto != autostart['on']:
                error = enable_autostart() if want_auto else disable_autostart()
                if error:
                    logging.error(f"[OTOMATIS] Task Scheduler '{AUTOSTART_TASK}' gagal diubah: {error}")
                    messagebox.showerror("Server Otomatis",
                                         f"Task Scheduler '{AUTOSTART_TASK}' tidak bisa "
                                         f"{'dibuat' if want_auto else 'dihapus'}:\n\n{error}", parent=win)
                    return
                autostart['on'] = want_auto
                if want_auto:
                    logging.info(f"[OTOMATIS] Server otomatis AKTIF: task '{AUTOSTART_TASK}' dibuat "
                                 "(menyala saat PC menyala, tanpa login).")
                    messagebox.showinfo("Server Otomatis Aktif",
                                        "Server Cmonitor akan menyala sendiri setiap PC ini menyala / restart, "
                                        "tanpa perlu login Windows.\n\n"
                                        "Mulai sekarang 'Nyalakan Server' menyalakan server di latar belakang: "
                                        "menutup panel ini tidak mematikannya.", parent=win)
                else:
                    logging.info(f"[OTOMATIS] Server otomatis NONAKTIF: task '{AUTOSTART_TASK}' dihapus.")
            win.destroy()

        btns = tk.Frame(win)
        btns.pack(pady=14)
        btn_save = themed_button(btns, "Simpan", save, width=12)
        btn_save.grid(row=0, column=0, padx=5)
        themed_button(btns, "Tutup", win.destroy, primary=False, width=12).grid(row=0, column=1, padx=5)
        if running:
            ent_port.config(state="disabled")
            chk_auto.config(state="disabled")
            btn_save.config(state="disabled")
        else:
            win.bind("<Return>", lambda e: save())
            ent_port.focus_set()
        win.bind("<Escape>", lambda e: win.destroy())

        # Tampil di tengah panel kontrol; panel tidak bisa diklik selama jendela ini terbuka
        win.update_idletasks()
        x = ctrl.winfo_rootx() + (ctrl.winfo_width() - win.winfo_width()) // 2
        win.geometry(f"+{max(x, 0)}+{ctrl.winfo_rooty() + 60}")
        win.grab_set()

    # Tombol ⚙ (Pengaturan Server) di kanan atas
    btn_settings = tk.Button(ctrl, text="⚙", command=open_settings, relief="flat", bd=0, cursor="hand2",
                             font=("Segoe UI Symbol", 14), bg=UI_BG, fg=UI_BLUE,
                             activebackground=UI_BLUE_LIGHT, activeforeground=UI_BLUE_DARK)
    btn_settings.place(relx=1.0, x=-10, y=8, anchor="ne")
    
    def on_closing_app():
        # Hanya server di panel ini yang ikut mati; server otomatis (proses lain) tetap berjalan
        if server_thread is not None and server_thread.is_alive():
            server_thread.shutdown()

        global current_file_handler
        if current_file_handler:
            root_logger.removeHandler(current_file_handler)
            current_file_handler.close()
            
        ctrl.destroy()
        os._exit(0)

    btn_frame = tk.Frame(ctrl)
    btn_frame.pack(pady=10)
    btn_start = themed_button(btn_frame, "Nyalakan Server", start_server)
    btn_start.grid(row=0, column=0, padx=5)
    btn_web = themed_button(btn_frame, "Buka Web Cmonitor", open_browser)
    btn_web.grid(row=0, column=1, padx=5)
    btn_stop = themed_button(btn_frame, "Matikan Server", stop_server, primary=False)
    btn_stop.grid(row=0, column=2, padx=5)
    btn_stop.config(state="disabled") # Disabled saat awal buka

    # =============================================================
    # BACKUP & RESTORE DATA (lihat apps/backup_manager.py)
    # =============================================================
    from apps import backup_manager as bm

    backup_frame = tk.Frame(ctrl)
    backup_frame.pack(pady=(0, 2))
    lbl_last_backup = tk.Label(ctrl, text="", font=(UI_FONT, 9, "bold"))
    lbl_last_backup.pack(pady=(0, 8))

    def refresh_last_backup():
        try:
            txt, color = bm.last_backup_text(INITIAL_CONFIG_FILE)
        except Exception as e:
            txt, color = f"Backup terakhir: tidak bisa dibaca ({e})", "#C62828"
        lbl_last_backup.config(text=txt, fg=color)

    def set_busy(busy):
        state = "disabled" if busy else "normal"
        btn_backup.config(state=state)
        btn_restore.config(state=state)
        btn_settings.config(state=state)   # config.ini tidak ditulis bersamaan dengan backup / restore
        if busy:
            btn_start.config(state="disabled")
        elif not server_running():
            btn_start.config(state="normal")

    def run_in_background(job, on_done):
        """Jalankan job di thread terpisah supaya jendela tidak 'Not Responding'."""
        result = {}
        def worker():
            try: result['ok'] = job()
            except Exception as e: result['err'] = e
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        def poll():
            if t.is_alive():
                ctrl.after(300, poll)
            else:
                on_done(result.get('ok'), result.get('err'))
        ctrl.after(300, poll)

    def do_backup():
        try:
            db_params = bm.read_db_params(INITIAL_CONFIG_FILE, decode_key)
        except Exception as e:
            messagebox.showerror("Backup Gagal", str(e)); return
        set_busy(True)
        logging.info("[BACKUP] Membuat backup database...")
        def job():
            return bm.create_backup(db_params, INITIAL_CONFIG_FILE, summary=bm.collect_summary(app))
        def done(path, err):
            set_busy(False); refresh_last_backup()
            if err:
                logging.error(f"[BACKUP] Gagal: {err}")
                messagebox.showerror("Backup Gagal", str(err))
            else:
                logging.info(f"[BACKUP] Berhasil: {path}")
                messagebox.showinfo("Backup Berhasil", f"Backup tersimpan di:\n\n{path}")
        run_in_background(job, done)

    def do_restore():
        if server_running():
            messagebox.showwarning("Matikan Server Dulu",
                                   "Restore hanya bisa dilakukan saat server MATI.\n\nKlik 'Matikan Server' terlebih dahulu.")
            return
        from tkinter import filedialog
        backup_dir = bm.get_backup_dir(INITIAL_CONFIG_FILE)
        zip_path = filedialog.askopenfilename(
            title="Pilih File Backup Cmonitor",
            initialdir=backup_dir if os.path.isdir(backup_dir) else BASE_PATH,
            filetypes=[("Backup Cmonitor", "Cmonitor_Backup_*.zip"), ("File ZIP", "*.zip")])
        if not zip_path: return
        try:
            manifest = bm.read_backup_manifest(zip_path)
            db_params = bm.read_db_params(INITIAL_CONFIG_FILE, decode_key)
        except Exception as e:
            messagebox.showerror("Restore Gagal", str(e)); return

        msg = (f"File: {os.path.basename(zip_path)}\n\n{bm.describe_summary(manifest)}\n\n"
               "⚠️ SEMUA DATA SAAT INI akan DIGANTI dengan isi backup ini.\n"
               "(Data saat ini otomatis disimpan dulu sebagai backup '_sebelum-restore'.)\n\n"
               "Lanjutkan restore?")
        if not messagebox.askyesno("Konfirmasi Restore", msg, icon="warning"): return

        set_busy(True)
        logging.info(f"[RESTORE] Memulihkan data dari {zip_path} ...")
        def job():
            return bm.restore_backup(zip_path, db_params, INITIAL_CONFIG_FILE, app=app)
        def done(safety_path, err):
            set_busy(False); refresh_last_backup()
            if err:
                logging.error(f"[RESTORE] Gagal: {err}")
                messagebox.showerror("Restore Gagal",
                                     f"{err}\n\nData TIDAK berubah (restore dibatalkan otomatis).")
            else:
                logging.info(f"[RESTORE] Berhasil. Backup pengaman: {safety_path}")
                messagebox.showinfo("Restore Berhasil",
                                    "Data berhasil dipulihkan.\n\nKlik 'Nyalakan Server' untuk mulai memakai Cmonitor lagi.\n\n"
                                    f"Backup data sebelum restore:\n{safety_path}")
        run_in_background(job, done)

    def open_backup_folder():
        folder = bm.get_backup_dir(INITIAL_CONFIG_FILE)
        try:
            os.makedirs(folder, exist_ok=True)
            os.startfile(folder)
        except Exception as e:
            messagebox.showerror("Error", f"Folder backup tidak bisa dibuka:\n{folder}\n\n{e}")

    btn_backup = themed_button(backup_frame, "Backup Data", do_backup)
    btn_backup.grid(row=0, column=0, padx=5)
    btn_restore = themed_button(backup_frame, "Restore Backup", do_restore, primary=False)
    btn_restore.grid(row=0, column=1, padx=5)
    btn_folder = themed_button(backup_frame, "Folder Backup", open_backup_folder, primary=False)
    btn_folder.grid(row=0, column=2, padx=5)
    refresh_last_backup()

    tk.Label(ctrl, text="Console Log", font=(UI_FONT, 9, "bold"), fg=UI_BLUE).pack(anchor="w", padx=20)
    log_frame = tk.Frame(ctrl)
    log_frame.pack(padx=20, pady=5, fill="both", expand=True)
    log_text = tk.Text(log_frame, state='disabled', bg="#F5F9FF", fg=UI_TEXT, font=("Consolas", 9), height=15,
                       relief="solid", bd=1, highlightthickness=0)
    log_scroll = tk.Scrollbar(log_frame, command=log_text.yview)
    log_text.configure(yscrollcommand=log_scroll.set)
    log_text.pack(side="left", fill="both", expand=True)
    log_scroll.pack(side="right", fill="y")

    root_logger = logging.getLogger()
    gui_handler = TkinterLogger(log_text)
    gui_handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    root_logger.addHandler(gui_handler)

    try:
        with open(new_log_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            log_text.configure(state='normal')
            log_text.insert(tk.END, "".join(lines[-20:]))
            log_text.see(tk.END)
            log_text.configure(state='disabled')
    except: pass

    # Server otomatis: sudah berjalan sejak PC menyala? Start otomatis terakhir gagal?
    if autostart['on']:
        logging.info(f"[OTOMATIS] Server otomatis aktif (task '{AUTOSTART_TASK}' saat PC menyala).")
        last = read_bg_status()
        if last.get('state') == 'failed' and not background_running():
            logging.warning(f"[OTOMATIS] Start otomatis terakhir GAGAL: {last.get('message') or '-'}")
            follow_log(last.get('log'))
    watch_background()

    # Intercept tombol X merah di pojok kanan atas jendela
    ctrl.protocol("WM_DELETE_WINDOW", on_closing_app)
    ctrl.eval('tk::PlaceWindow . center')
    ctrl.mainloop()

# =================================================================
# DATABASE & APLIKASI Cmonitor (dipakai panel kontrol dan server otomatis)
# =================================================================
def read_db_settings():
    """(uri, uri tersensor) dari config.ini [DATABASE]; (None, None) kalau belum ada."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(INITIAL_CONFIG_FILE)
    if 'DATABASE' not in cp:
        return None, None
    raw_db_pass = decode_key(cp['DATABASE']['db_pass'])
    db_p = urllib.parse.quote_plus(raw_db_pass)
    db_u = cp['DATABASE']['db_user']
    db_h = cp['DATABASE']['db_host']
    db_n = cp['DATABASE']['db_name']
    return (f"postgresql://{db_u}:{db_p}@{db_h}:5432/{db_n}",
            f"postgresql://{db_u}:***_ENCRYPTED_***@{db_h}:5432/{db_n}")


def wait_for_database(timeout=DB_WAIT_SECONDS, interval=5, should_stop=lambda: False):
    """Tunggu PostgreSQL siap. Saat PC baru menyala, service database bisa siap SETELAH server otomatis jalan.
    Return None kalau tersambung, atau pesan error terakhir."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    uri, _ = read_db_settings()
    if not uri:
        return "config.ini tidak punya bagian [DATABASE]"
    deadline = time.monotonic() + timeout
    attempt = 0
    while True:
        attempt += 1
        engine = create_engine(uri, poolclass=NullPool)
        try:
            with engine.connect() as conn:
                conn.execute(text('SELECT 1'))
            if attempt > 1:
                logging.info(f"[OTOMATIS] Database siap (percobaan ke-{attempt}).")
            return None
        except Exception as e:
            lines = str(e).strip().splitlines()
            error = lines[0][:300] if lines else type(e).__name__
        finally:
            engine.dispose()
        if attempt == 1:
            logging.info(f"[OTOMATIS] Menunggu database PostgreSQL siap (maks. {timeout} detik): {error}")
        if time.monotonic() >= deadline or should_stop():
            return error
        time.sleep(interval)


def build_app():
    """Muat Cmonitor: Flask app, database, migrasi, akun admin pertama."""
    # Sebelum config.ini dibaca di bawah: penulisan config.ini berikutnya (injeksi admin) ikut membawa [RELAY]
    relay_key, relay_port = ensure_relay_settings()

    import apps.authentication.routes
    import apps.home.routes
    from flask import send_from_directory
    from flask_login import login_required
    from apps import create_app, db
    from apps.config import config_dict
    from apps.authentication.models import Users

    cp = configparser.ConfigParser(interpolation=None)
    cp.read(INITIAL_CONFIG_FILE)

    uri, masked_uri = read_db_settings()
    if uri:
        config_dict['Production'].SQLALCHEMY_DATABASE_URI = uri
        logging.info("[SECURE] Target DB Locked & Parsed securely.")

    # SECRET_KEY acak, TIDAK disimpan ke file: cookie login tidak bisa dipalsukan
    # dan cookie dari sesi sebelumnya tidak berlaku lagi.
    # Kunci juga diganti setiap kali tombol "Nyalakan Server" ditekan (lihat rotate_session_key) ->
    # server dinyalakan ulang = semua user harus login lagi.
    if not os.getenv('SECRET_KEY'):
        config_dict['Production'].SECRET_KEY = secrets.token_hex(32)

    app = create_app(config_dict['Production'])
    # Update Manual dari PC lain membaca NVR lewat Cmonitor Relay di PC itu (apps/home/relay_link.py)
    app.config['RELAY_KEY'] = relay_key
    app.config['RELAY_PORT'] = relay_port

    # Server multi-thread: hanya GET (memuat) yang paralel, perubahan data tetap satu per satu
    from apps.server_gate import WriteGate
    app.wsgi_app = WriteGate(app.wsgi_app)

    # Tampilkan Info DB secara disensor
    if masked_uri:
        logging.info(f"[SECURE] Database Configuration Loaded: {masked_uri}")
    
    with app.app_context():
        try:
            db.create_all()
            logging.info("[DB] Sinkronisasi tabel PostgreSQL berhasil.")
        except Exception as e:
            logging.error(f"[DB] ERROR PEMBUATAN TABEL: {e}")

        # Migrasi kolom baru + index. Tiap perintah berdiri sendiri: 1 gagal tidak membatalkan yang lain.
        # Index = daftar terurut (kamera / tanggal -> lokasi baris) supaya query tidak membaca seluruh tabel
        # riwayat, yang bertambah setiap Update to Report. Dibuat sekali; start berikutnya dilewati (IF NOT EXISTS).
        #   (camera_id, snapshot_date): cek snapshot hari ini per kamera saat Update to Report,
        #                               data per site untuk Weekly & export Excel
        #   (snapshot_date)           : tanggal report terbaru (dashboard), filter rentang tanggal semua site
        for ddl in (
            'ALTER TABLE camera ADD COLUMN IF NOT EXISTS internal_ip VARCHAR(50)',
            'ALTER TABLE site ADD COLUMN IF NOT EXISTS daily_report_time VARCHAR(10)',
            'ALTER TABLE weekly_status_snapshot ADD COLUMN IF NOT EXISTS is_ctp BOOLEAN DEFAULT FALSE',
            'CREATE INDEX IF NOT EXISTS ix_wss_camera_date ON weekly_status_snapshot (camera_id, snapshot_date)',
            'CREATE INDEX IF NOT EXISTS ix_wss_date ON weekly_status_snapshot (snapshot_date)',
            'CREATE INDEX IF NOT EXISTS ix_hdd_camera_date ON hdd_status_history (camera_id, snapshot_date)',
            'CREATE INDEX IF NOT EXISTS ix_hdd_date ON hdd_status_history (snapshot_date)',
        ):
            try:
                db.session.execute(text(ddl))
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                logging.warning(f"[DB] Migrasi dilewati ({ddl}): {e}")

        try:
            if 'CREDENTIALS' in cp:
                setup_user = cp['CREDENTIALS']['USERNAME']
                raw_web_pass = decode_key(cp['CREDENTIALS']['PASSWORD']) 
                
                if raw_web_pass != "" and not Users.query.filter_by(username=setup_user).first():
                    
                    # Password dikirim mentah: model Users meng-hash password sendiri.
                    new_admin = Users(
                        username=setup_user, 
                        email=cp['CREDENTIALS']['EMAIL'], 
                        password=raw_web_pass, 
                        role='Superadmin'
                    )
                    db.session.add(new_admin)
                    db.session.commit()
                    
                    db.session.execute(text(f"""
                        UPDATE users SET 
                        can_manage_users=TRUE, can_view_dashboard=TRUE, can_view_report=TRUE,
                        can_edit_daily_report=TRUE, can_manage_master_location=TRUE, can_view_sts=TRUE,
                        can_manage_email_settings=TRUE, can_manage_system_settings=TRUE, can_view_weekly_report=TRUE,
                        can_view_weekly_hdd=TRUE, can_view_daily_report=TRUE, can_view_daily_camera=TRUE,
                        can_view_daily_hdd=TRUE, can_view_sts_management=TRUE, can_manage_sts_log=TRUE,
                        can_view_sts_archive=TRUE
                        WHERE username='{setup_user}'
                    """))
                    db.session.commit()
                    logging.info(f"[DB] SUKSES: Admin '{setup_user}' berhasil disuntik masuk!")
                    
                    cp.set('CREDENTIALS', 'PASSWORD', '*** TERHAPUS OLEH SISTEM ***')
                    with open(INITIAL_CONFIG_FILE, 'w') as f:
                        cp.write(f)
                    logging.info("[SECURE] Jejak Password Web telah dibumihanguskan dari config.ini!")
                    
                else:
                    logging.info(f"[DB] Pengecekan Admin: Sudah Aman.")
        except Exception as e:
            logging.error(f"[DB] FATAL ERROR SAAT INJEKSI: {e}")
            db.session.rollback()

    # Foto CCTV hanya bisa dibuka oleh user yang sudah login
    @app.route('/media/<path:filename>')
    @login_required
    def custom_media(filename): return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

    # Versi kecil foto untuk tabel Weekly (dibuat otomatis kalau belum ada, lihat apps/home/thumbnails.py)
    @app.route('/media_thumb/<path:filename>')
    @login_required
    def custom_media_thumb(filename):
        from apps.home.thumbnails import send_thumbnail
        return send_thumbnail(app.config['UPLOAD_FOLDER'], filename)

    return app


# =================================================================
# SERVER OTOMATIS: run.exe --background (Task Scheduler, tanpa jendela, tanpa login)
# =================================================================
def run_background():
    """Jalankan server Cmonitor tanpa jendela sampai panel kontrol memintanya berhenti. Return kode keluar."""
    lock = ServerLock(BG_LOCK_FILE)
    try:
        # Dicoba beberapa kali: panel kontrol yang sedang mengecek memegang kunci ini sesaat
        for _ in range(3):
            if lock.acquire():
                break
            time.sleep(0.5)
        else:
            return 0                # server otomatis sudah berjalan (task dijalankan 2x)
    except OSError:
        return 1
    log_path = None
    try:
        log_path = open_session_log("_otomatis")
        return _serve_background(log_path)
    except Exception as e:
        logging.exception(f"[OTOMATIS] Server otomatis berhenti karena error: {e}")
        write_bg_status(state='failed', message=f"Error: {e}", port=None, pid=os.getpid(),
                        log=log_path, started=time.time())
        return 1
    finally:
        lock.release()


def _serve_background(log_path):
    started = time.time()

    def status(state, message='', port=None):
        write_bg_status(state=state, message=message, port=port, pid=os.getpid(), log=log_path, started=started)

    def stop_requested():
        return os.path.exists(BG_STOP_FILE)

    def fail(message):
        logging.error(f"[OTOMATIS] {message}")
        status('failed', message)
        return 1

    remove_file(BG_STOP_FILE)           # sisa permintaan berhenti dari sesi sebelumnya
    status('starting', 'Menunggu database...')
    logging.info("[OTOMATIS] Server otomatis dinyalakan (tanpa jendela).")

    if not os.path.exists(INITIAL_CONFIG_FILE):
        return fail("config.ini belum ada: buka Cmonitor sekali secara manual untuk Setup Awal.")
    error = wait_for_database(should_stop=stop_requested)
    if stop_requested():
        remove_file(BG_STOP_FILE)
        status('stopped', 'Dibatalkan dari panel kontrol.')
        logging.info("[OTOMATIS] Dibatalkan dari panel kontrol sebelum server menyala.")
        return 0
    if error:
        return fail(f"Database PostgreSQL tidak bisa dihubungi setelah {DB_WAIT_SECONDS} detik: {error}")

    try:
        app = build_app()
    except Exception as e:
        logging.exception("[OTOMATIS] Cmonitor gagal dimuat")
        return fail(f"Cmonitor gagal dimuat: {e}")

    port = read_server_port()
    if port_in_use(port):
        return fail(f"Port {port} sedang dipakai program lain. Ganti port lewat ⚙ di panel kontrol.")
    try:
        server = FlaskServerThread(app, port)
    except (OSError, SystemExit) as e:
        detail = str(e) if isinstance(e, OSError) else "sedang dipakai atau diblokir Windows"
        return fail(f"Port {port} tidak bisa dipakai ({detail}).")
    rotate_session_key(app)
    server.start()
    status('running', port=port)
    logging.info(f"[SYSTEM] Server Flask berhasil dihidupkan pada Port {port} (server otomatis, tanpa jendela).")
    ip = lan_address()
    if ip:
        logging.info(f"[SYSTEM] Alamat dari PC lain: http://{ip}:{port}")

    while server.is_alive() and not stop_requested():
        time.sleep(1)
    if not server.is_alive():
        return fail("Server web berhenti sendiri (lihat log).")
    logging.info("[OTOMATIS] Permintaan Matikan Server dari panel kontrol: server dimatikan secara aman...")
    server.shutdown()
    server.join(15)
    remove_file(BG_STOP_FILE)
    status('stopped', 'Dimatikan dari panel kontrol.')
    logging.info("[OTOMATIS] Server otomatis telah dimatikan.")
    return 0


# =================================================================
# MAIN
# =================================================================
if __name__ == "__main__":
    if BACKGROUND_ARG in sys.argv[1:]:
        # Dari Task Scheduler: tanpa jendela, tanpa Setup Awal (lihat run_background)
        exit_code = run_background()
        logging.shutdown()
        os._exit(exit_code)          # thread scan yang masih tersisa tidak menahan proses
    setup_first_admin()
    start_controller_gui(build_app())
