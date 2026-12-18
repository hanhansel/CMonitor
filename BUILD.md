# Cmonitor – Tech Stack & Build

Cmonitor is a Windows-hosted web application that monitors CCTV NVRs on a local network:
camera status, HDD health, snapshots, weekly and daily reports, and incident tickets.

Tested with **Uniview (UNV)** and **Hikvision** NVRs.

## Tech stack

| Area | Technology | Used for |
|---|---|---|
| Languages | Python 3.13, HTML (Jinja2), JavaScript, CSS | Backend, server-side templates, UI |
| Web backend | Flask 3.1, Werkzeug, Jinja2 | Routes, templates, embedded HTTP server |
| Auth & forms | Flask-Login, Flask-WTF / WTForms | Session login with optional "Ingat saya" (new session key on every server start), optional per-menu permissions |
| Database | PostgreSQL 16, SQLAlchemy 2.0, Flask-SQLAlchemy, psycopg2 | Devices, status history, tickets |
| Device integration | requests (HTTP Digest auth), JSON / XML (ElementTree), ThreadPoolExecutor | Parallel polling of NVR APIs: channel status, snapshots (one at a time per NVR, failed ones retried once with a longer timeout), HDD status |
| Security | cryptography (Fernet), PBKDF2-SHA512 | Encrypted NVR / SMTP passwords at rest, hashed user passwords |
| Reporting | openpyxl, Pillow | Excel exports (per site / per year) with embedded snapshots |
| Notifications | smtplib (STARTTLS) | Ticket summary emails |
| Video / CV | OpenCV (DNN, MobileNet-SSD), MJPEG streaming | Optional live view with person detection (model files not included) |
| Desktop | Tkinter | Server control panel: start / stop, logs, backup & restore |
| Start at boot | Windows Task Scheduler (`schtasks`, task XML) | Optional: server starts when the PC starts, without a Windows login |
| Relay | http.server, http.client, Tkinter (standard library only) | Cmonitor Relay: forwards the server's NVR requests through a VPN on another PC |
| Backup | pg_dump / pg_restore | One-click backup of database + encryption key, transactional restore |
| Frontend | Bootstrap 4 (Datta Able), jQuery, Font Awesome, Feather icons, SortableJS, Flatpickr | Dashboard UI, drag-and-drop ordering, time pickers |
| Packaging | PyInstaller 6, Inno Setup 6 | Windows executable and installer |

## Requirements

- Windows 10 / 11 (x64)
- Python 3.13
- PostgreSQL 16, with a database named `cmonitor_db` (`createdb -U postgres cmonitor_db`)
- Network access to the NVRs: directly, or through Cmonitor Relay on a PC that has the VPN (see below)
- For packaging only: PyInstaller 6.x, Inno Setup 6 (optional)

## Run from source

```
pip install -r requirements.txt
python run.py
```

The first start opens a setup window (admin account + PostgreSQL password) and creates
`config.ini` and the encryption key `system_data/.sys_config.key`.
Click **Nyalakan Server** in the control panel, then open http://localhost:5001.
The port can be changed with the ⚙ button in the control panel; the same window shows the
address other PCs on the network can use.

## Build

Build from the project virtual environment, so only the packages in `requirements.txt` are bundled:

```
python -m venv .venv                     # once
.venv\Scripts\activate
pip install -r requirements.txt pyinstaller
pyinstaller relay.spec                   # -> dist/Cmonitor_Relay.exe (build this first)
pyinstaller run.spec                     # -> dist/run/run.exe (bundles dist/Cmonitor_Relay.exe)
iscc cmonitor_installer.iss              # optional installer -> Output/
```

`run.spec` bundles `dist/Cmonitor_Relay.exe` so it can be downloaded from the dashboard; it prints
a warning and builds without it if `relay.spec` was not built first. The installer needs no change
for the relay; on uninstall it stops and removes the start-at-boot task (see below).

`run.spec` also excludes packages Cmonitor does not use (IPython/Jupyter, matplotlib, pandas,
PySide6, babel), which otherwise get pulled in when building from a Python install that has them.

No icon files are included: the executables and the installer use the default Windows icons.

## Cmonitor Relay (scanning through a VPN on another PC)

When the NVRs are only reachable through a VPN that runs on a laptop, not on the Cmonitor
server, **Update Manual** pressed from that laptop scans through **Cmonitor Relay** on it:

1. The server asks the relay on the PC that pressed the button (its browser address, port `5090`).
2. The relay forwards the server's GET requests to the NVRs through that PC's network and returns
   the answers unchanged. Windows on that PC picks the path, exactly as when Cmonitor itself ran
   there: site addresses go through the VPN, NVRs on public IPs through the normal internet
   connection. Digest login, parsing, snapshots and the database stay on the server; the relay
   stores no NVR passwords.
3. Pressed on the server PC itself, Update Manual scans directly.

First use on a laptop:

1. With the VPN **off**, open Cmonitor in the browser and press Update Manual. The popup offers
   **Unduh Cmonitor Relay**; open the downloaded `Cmonitor_Relay.exe` (choose *Allow access* if
   Windows asks about network access; unsigned files may need *More info → Run anyway*).
2. The relay window asks to allow the server: **Izinkan**. If the VPN uses the same address range
   as the local network, Windows then asks once (UAC) to add a host route to the server through
   the local network. The route is persistent.
3. The scan starts by itself once the relay is ready.

After that: open `Cmonitor_Relay.exe` (it opens Cmonitor in the browser), connect the VPN to one
site, and press Update Manual. If more than one site has AI Report on, Cmonitor lists them first
(**Lanjutkan** / **Batal**): NVRs of sites the VPN is not connected to are recorded as not
checkable. Sites whose NVRs have public IPs can be scanned with the VPN off; the relay still has
to be open.

The relay only serves the paired server address with the key from `config.ini`, only GET, only
`http://` to numeric IPv4 addresses, private or public (never the laptop itself, the server,
loopback, multicast or reserved ranges), and closes itself after 30 minutes without requests.
Answers are passed to the server while they are still being read from the NVR, so a slow snapshot
over a weak site uplink is only limited by the time between data pieces, as on a direct connection.
A refused address shows as "Cmonitor Relay menolak alamat NVR ini" in the scan result. If the relay
window shows a route warning, click **Perbaiki rute ke server**. Relay settings and log:
`%APPDATA%\Cmonitor Relay\relay.ini` / `relay.log` (`port` there must match `[RELAY] port` on the
server).

## Start at boot (no Windows login)

Control panel → ⚙ → **Nyalakan server otomatis saat PC menyala** (only while the server is off).
This creates the Task Scheduler task `Cmonitor Server`: 30 seconds after Windows starts it runs
`run.exe --background` as the SYSTEM account, without a window and without anyone logging in.
The background server waits up to 3 minutes for PostgreSQL, then serves on the configured port.

- The control panel recognises the background server: **Matikan Server** asks it to stop safely
  (forced through Task Scheduler after 20 seconds), **Nyalakan Server** starts it again through the
  task, and closing the panel leaves it running. Its log appears in the panel's Console Log.
- Changing the port or the checkbox requires the server to be off. Restore also requires it off.
- Files in `app_logs/`: `server_otomatis.lock` (held while the background server runs),
  `server_otomatis.json` (last state, port, log file), `server_otomatis.stop` (stop request),
  and one `<date>_otomatis.log` per start.
- Run the server once from the panel before turning this on, so the Windows Firewall rule for
  `run.exe` exists (the background server cannot show the *Allow access* prompt).
- If the PC is shut down (not restarted) with Windows *Fast Startup* on, check that the server
  came back; restarts always start it.

## Configuration (`config.ini`)

| Section | Key | Meaning |
|---|---|---|
| `[DATABASE]` | `db_host`, `db_user`, `db_pass`, `db_name` | Written by the setup window (`db_pass` is stored encoded) |
| `[SERVER]` | `port` | Web port (default `5001`), set with the ⚙ button in the control panel |
| `[ACCESS]` | `enabled = true` | Turn on per-menu permissions (default: off, every logged-in account has full access) |
| `[RELAY]` | `key` | Secret shared with Cmonitor Relay, created automatically on first start (keep private) |
| `[RELAY]` | `port` | Cmonitor Relay port on the laptops (default `5090`) |
| `[BACKUP]` | `folder` | Backup folder (default: `C:\Cmonitor_Backup`) |
| `[BACKUP]` | `pg_bin_dir` | Folder with `pg_dump.exe` / `pg_restore.exe`, if not found automatically |

The ticket number format and the example SMTP server / sender address shown in the UI are set in
`apps/branding.py`.

## Upgrading an installation

1. Control panel → **Backup Data**, then **Matikan Server** (a running background server keeps
   `run.exe` in use) and close the panel.
2. Install the new version over the old one.
3. Keep `config.ini`, `system_data/` (without the key, stored NVR passwords cannot be
   decrypted), `data_storage/` (snapshots) and `app_logs/`.
4. Log in, open every menu and run one scan.
