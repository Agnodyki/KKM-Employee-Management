import os
import sys


os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'salarysoftware.settings')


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
        from django.core.management import execute_from_command_line

        execute_from_command_line(['kkm-salary', 'backup_database'])
    else:
        from django.core.management import execute_from_command_line

        execute_from_command_line(['kkm-salary', *sys.argv[1:]])


if __name__ == '__main__':
    main()
