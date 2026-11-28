# -*- mode: python ; coding: utf-8 -*-

import os
import shutil


def _bin(nome):
    r"""Localiza ffmpeg/ffprobe no PATH (fallback: C:\ffmpeg\bin)."""
    caminho = shutil.which(nome) or rf"C:\ffmpeg\bin\{nome}.exe"
    return caminho

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[(_bin('ffmpeg'), '.'), (_bin('ffprobe'), '.')],
    datas=[('assets', 'assets')],
    hiddenimports=['yt_dlp'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# O ambiente de build desta máquina tem, no PATH, shims "api-ms-win-*" e uma
# ICU 78 (runtime do Codex) que o PyInstaller copia como dependência. Elas
# sombreiam as DLLs equivalentes do Windows e fazem o Qt falhar ao importar
# (ERROR_PROC_NOT_FOUND). No bundle, essas APIs vêm do próprio Windows.
_EXCLUIR = ("api-ms-win-", "icuuc", "icudt")
a.binaries = [
    b for b in a.binaries
    if not os.path.basename(b[0]).lower().startswith(_EXCLUIR)
]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ViraTudo',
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
    icon=['assets\\icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ViraTudo',
)
