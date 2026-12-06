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

# Package data discovery can include development-only settings files such as
# salarysoftware/test.settings.env. Never ship environment files or databases
# inside the application bundle; runtime settings are created by postinst.
datas = [
    data
    for data in datas
    if Path(data[0]).suffix not in {'.env', '.sqlite3', '.db'}
]
datas.append((str(PROJECT_ROOT / 'build' / 'staticfiles'), 'staticfiles'))
if (PROJECT_ROOT / 'templates').is_dir():
    datas.append((str(PROJECT_ROOT / 'templates'), 'templates'))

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
