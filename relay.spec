# -*- mode: python ; coding: utf-8 -*-
# Cmonitor Relay: 1 file exe kecil untuk PC yang memakai VPN ke site (lihat cmonitor_relay.py).
# Compile SEBELUM run.spec: dist/Cmonitor_Relay.exe ikut dibawa run.spec supaya bisa diunduh dari dashboard Cmonitor.
# Hanya memakai library bawaan Python (http.server, tkinter): tidak ada Flask / database / password NVR.

a = Analysis(
    ['cmonitor_relay.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Cmonitor_Relay',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=False,    # admin hanya diminta saat memasang rute ke server (UAC sekali)
)
