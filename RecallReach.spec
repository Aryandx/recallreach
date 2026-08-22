# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller build for RecallReach.

The frontend and sample registers are read at runtime from disk, so they have to
be carried as data rather than imported. Uvicorn and FastAPI both resolve parts
of themselves dynamically, which PyInstaller's static analysis cannot see — hence
the explicit hiddenimports.
"""

block_cipher = None

a = Analysis(
    ['launcher.py'],
    pathex=['backend'],
    binaries=[],
    datas=[
        ('frontend', 'frontend'),
        ('samples/purchase_register.csv', 'samples'),
        ('samples/pharmacy_inventory_full.csv', 'samples'),
        ('samples/pharmacy_inventory_large.csv', 'samples'),
        ('samples/pharmacy_inventory_2k.csv', 'samples'),
        ('backend', 'backend'),
    ],
    hiddenimports=[
        # uvicorn resolves these by string at startup
        'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto',
        'uvicorn.protocols', 'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto', 'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        # application modules imported via sys.path, not as a package
        'main', 'db', 'auth', 'cdsco', 'csvimport', 'ledger', 'mailer',
        'matcher', 'metrics', 'migrations', 'normalize', 'realtime',
        'stats', 'sync', 'seed', 'reset_shelf',
        'rapidfuzz', 'rapidfuzz.fuzz', 'rapidfuzz.process',
        'email.mime.text', 'email.mime.multipart',
    ],
    hookspath=[],
    runtime_hooks=[],
    # Optional cloud paths. Bundling them adds ~40 MB for features a desktop
    # user cannot configure anyway; the code imports them lazily and falls back.
    excludes=['boto3', 'botocore', 'psycopg2', 'psycopg2-binary',
              'matplotlib', 'numpy', 'PIL', 'tkinter', 'pytest'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas, [],
    name='RecallReach',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,          # the console prints the sign-in credentials
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
