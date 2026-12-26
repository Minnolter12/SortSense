# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller build specification for SortSense.
Packages SortSense as a standalone Windows One-Folder desktop application.
Excludes extraneous global packages (torch, pandas, scipy, etc.) to keep build fast and lean.
"""

import importlib.util
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Collect all CustomTkinter theme JSONs and font assets
ctk_datas = collect_data_files('customtkinter')

# Additional project assets
extra_datas = [
    ('assets', 'assets'),
    ('LICENSE', '.'),
    ('THIRD_PARTY_NOTICES.md', '.'),
    ('README.md', '.'),
] + ctk_datas + collect_data_files('pypdfium2_raw') + collect_data_files('pypdfium2')

# Hidden imports to ensure dynamic modules are discovered
hidden_imports = (
    collect_submodules('customtkinter')
    + collect_submodules('watchdog')
    + collect_submodules('app.intent')
    + [
        'pypdf',
        'pypdfium2',
        'tesserocr',
        'PIL',
        'pydantic',
        'pydantic_core',
        'watchdog.observers.read_directory_changes',
    ]
)

# Optional AI client: bundled only when it was installed (pip install -r requirements-ai.txt)
if importlib.util.find_spec('ollama') is not None:
    hidden_imports += collect_submodules('ollama') + ['httpx', 'httpcore']

# Exclude unnecessary dev/server/ML dependencies from global environment
excludes = [
    'pytest',
    '_pytest',
    'unittest',
    'fastapi',
    'uvicorn',
    'starlette',
    'torch',
    'torchvision',
    'torchaudio',
    'scipy',
    'pandas',
    'matplotlib',
    'IPython',
    'ipykernel',
    'jupyter',
    'notebook',
    'sklearn',
    'cv2',
    'tensorboard',
    'lxml',
]

a = Analysis(
    ['sortsense.py'],
    pathex=['.'],
    binaries=[],
    datas=extra_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(
    a.pure,
    a.zipped_data,
    cipher=block_cipher,
)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SortSense',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # Windowed GUI application (no black terminal popup)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='SortSense',
)
