import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'salarysoftware.settings')


def _backup_database():
    import django
    from django.conf import settings

    django.setup()
    database = settings.DATABASES['default']
    if database['ENGINE'] != 'django.db.backends.sqlite3':
        raise SystemExit('The backup command supports the configured SQLite database only.')
    source_path = Path(database['NAME'])
    if not source_path.is_file():
        raise SystemExit(f'Database file does not exist: {source_path}')

    data_dir = Path(os.environ.get('KKM_DATA_DIR', source_path.parent))
    backup_dir = data_dir / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    destination_path = backup_dir / f'kkm-salary-{timestamp}.sqlite3'

    try:
        with sqlite3.connect(source_path) as source:
            with sqlite3.connect(destination_path) as destination:
                source.backup(destination)
        destination_path.chmod(0o600)
    except sqlite3.Error as exc:
        destination_path.unlink(missing_ok=True)
        raise SystemExit(f'Database backup failed: {exc}') from exc
    print(f'Database backup created: {destination_path}')


def _run_server():
    address = os.environ.get('KKM_BIND_ADDRESS', '127.0.0.1').strip()
    port = os.environ.get('KKM_PORT', '8000').strip()
    try:
        port_number = int(port)
    except ValueError as exc:
        raise SystemExit('KKM_PORT must be a whole number between 1 and 65535.') from exc
    if not 1 <= port_number <= 65535:
        raise SystemExit('KKM_PORT must be a whole number between 1 and 65535.')
    if not address:
        raise SystemExit('KKM_BIND_ADDRESS cannot be empty.')

    sys.argv = [
        'gunicorn',
        '--bind',
        f'{address}:{port_number}',
        '--workers',
        os.environ.get('KKM_WORKERS', '2'),
        '--access-logfile',
        '-',
        '--error-logfile',
        '-',
        'salarysoftware.wsgi:application',
    ]
    from gunicorn.app.wsgiapp import run

    run()


def main():
    if len(sys.argv) < 2:
        raise SystemExit(
            'Usage: kkm-salary server | backup | <Django management command>'
        )
    command = sys.argv[1]
    if command == 'server':
        _run_server()
    elif command == 'backup':
        if len(sys.argv) != 2:
            raise SystemExit('Usage: kkm-salary backup')
        _backup_database()
    else:
        from django.core.management import execute_from_command_line

        execute_from_command_line(['kkm-salary', *sys.argv[1:]])


if __name__ == '__main__':
    main()
