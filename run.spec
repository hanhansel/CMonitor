# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

# Sertakan semua modul di dalam package apps
semua_modul_apps = collect_submodules('apps')

# Daftar eksplisit sebagai cadangan jika collect_submodules melewatkan modul
semua_modul_apps.extend([
    'apps.home.ai_report',
    'apps.home.hdd_checker',
    'apps.home.ai_processing',
    'apps.home.routes',
    'apps.home.models'
])

# Paket yang TIDAK dipakai Cmonitor, tapi ikut terbawa (~190 MB) kalau compile dari Python yang juga punya
# Jupyter / IPython. Rantainya: flask.cli -> python-dotenv -> IPython -> matplotlib -> pandas -> PySide6.
# Semua import ke paket ini dari Flask / Flask-WTF / WTForms memakai try/except, jadi aman dibuang.
# Compile dari .venv proyek (isinya hanya requirements.txt) tetap disarankan; daftar ini pengaman.
EXCLUDES = [
    # Jupyter / IPython
    'dotenv', 'IPython', 'ipykernel', 'jupyter_client', 'jupyter_core', 'matplotlib_inline',
    'nbformat', 'fastjsonschema', 'jsonschema', 'jsonschema_specifications', 'referencing', 'rpds',
    'rfc3987_syntax', 'lark', 'isoduration', 'arrow', 'tornado', 'zmq', 'traitlets', 'comm', 'debugpy',
    'prompt_toolkit', 'wcwidth', 'pygments', 'jedi', 'parso', 'stack_data', 'executing', 'asttokens',
    'pure_eval', 'decorator', 'nest_asyncio', 'nest_asyncio2',
    # Grafik & analisis data
    'matplotlib', 'mpl_toolkits', 'contourpy', 'kiwisolver', 'cycler', 'pyparsing', 'fontTools',
    'dateutil', 'pandas',
    # GUI Qt
    'PySide6', 'shiboken6',
    # Terjemahan multi-bahasa (opsional di Flask-WTF / WTForms, tidak dipakai)
    'babel', 'pytz',
]

# Cmonitor Relay (relay.spec) ikut di dalam paket Cmonitor supaya bisa diunduh dari dashboard (tombol Unduh Cmonitor Relay).
# Compile relay.spec DULU, baru run.spec (lihat BUILD.md).
import os
RELAY_EXE = os.path.join(SPECPATH, 'dist', 'Cmonitor_Relay.exe')
RELAY_DATAS = []
if os.path.isfile(RELAY_EXE):
    RELAY_DATAS.append((RELAY_EXE, '.'))
else:
    print('PERINGATAN: dist/Cmonitor_Relay.exe belum ada -> compile relay.spec dulu. '
          'Tanpa file ini, tombol Unduh Cmonitor Relay di dashboard tidak berfungsi.')

a = Analysis(
    ['run.py'],
    pathex=[],
    binaries=[],
    datas=[('apps/templates', 'apps/templates'), ('apps/static', 'apps/static')] + RELAY_DATAS,
    hiddenimports=semua_modul_apps,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='run',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='run',
)