from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


PROJECT_ROOT = Path(SPECPATH).parent
PACKAGES = (
    'core',
    'employee',
    'payscale',
    'salary',
    'deductions',
    'leave',
    'increment',
    'dutyallowance',
    'annual',
    'incometax',
    'salarysoftware',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.db.backends.sqlite3',
    'gunicorn',
    'openpyxl',
    'reportlab',
    'argon2',
    'whitenoise',
)

datas = collect_data_files('django')
for package in PACKAGES:
    datas.extend(collect_data_files(package))
datas.append((str(PROJECT_ROOT / 'build' / 'staticfiles'), 'staticfiles'))

hiddenimports = []
for package in PACKAGES:
    hiddenimports.extend(collect_submodules(package))
hiddenimports.extend((
    'salarysoftware.wsgi',
    'django.core.management.commands.migrate',
    'django.contrib.auth.management.commands.createsuperuser',
))

a = Analysis(
    [str(PROJECT_ROOT / 'packaging' / 'kkm_salary_entry.py')],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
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
    [],
    exclude_binaries=True,
    name='kkm-salary',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='kkm-salary',
)
