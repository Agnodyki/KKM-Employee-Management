import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.db import connections


class DatabaseBackupError(RuntimeError):
    pass


def _database_path():
    database = settings.DATABASES['default']
    if database['ENGINE'] != 'django.db.backends.sqlite3':
        raise DatabaseBackupError(
            'Database backup and restore currently support SQLite only.',
        )
    path = Path(database['NAME'])
    if str(path) == ':memory:':
        raise DatabaseBackupError('An in-memory database cannot be backed up.')
    return path


def _write_sqlite_copy(source_path, target_path):
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = target_path.with_name(f'.{target_path.name}.tmp')
    try:
        with sqlite3.connect(source_path, timeout=30) as source:
            with sqlite3.connect(temporary_path, timeout=30) as destination:
                source.backup(destination)
                result = destination.execute('PRAGMA quick_check').fetchone()
                if not result or result[0] != 'ok':
                    raise DatabaseBackupError(
                        f'SQLite integrity check failed for {source_path}.',
                    )
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, target_path)
    except Exception as exc:
        temporary_path.unlink(missing_ok=True)
        if isinstance(exc, DatabaseBackupError):
            raise
        raise DatabaseBackupError(f'Database copy failed: {exc}') from exc


def _prune_backups(directory, retention_count):
    backups = sorted(
        directory.glob('kkm-salary-*.sqlite3'),
        key=lambda path: path.name,
        reverse=True,
    )
    for old_backup in backups[retention_count:]:
        old_backup.unlink()


def create_database_backup():
    source_path = _database_path()
    if not source_path.is_file():
        raise DatabaseBackupError(f'Database file does not exist: {source_path}')

    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    filename = f'kkm-salary-{timestamp}.sqlite3'
    destinations = [Path(settings.KKM_BACKUP_DIR)]
    secondary = getattr(settings, 'KKM_BACKUP_SECONDARY_DIR', None)
    if secondary:
        secondary_path = Path(secondary)
        if secondary_path.resolve() != destinations[0].resolve():
            destinations.append(secondary_path)

    created = []
    try:
        for directory in destinations:
            target_path = directory / filename
            _write_sqlite_copy(source_path, target_path)
            created.append(target_path)
        for directory in destinations:
            _prune_backups(directory, settings.KKM_BACKUP_RETENTION_COUNT)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return created


def restore_database_backup(backup_path):
    source_path = Path(backup_path).expanduser().resolve()
    database_path = _database_path().resolve()
    if source_path == database_path:
        raise DatabaseBackupError('The current database cannot be its own restore source.')
    if not source_path.is_file():
        raise DatabaseBackupError(f'Backup file does not exist: {source_path}')

    try:
        with sqlite3.connect(source_path, timeout=30) as source:
            result = source.execute('PRAGMA quick_check').fetchone()
            if not result or result[0] != 'ok':
                raise DatabaseBackupError('The selected backup failed its integrity check.')
    except sqlite3.Error as exc:
        raise DatabaseBackupError(f'The selected file is not a valid SQLite backup: {exc}') from exc

    database_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix='.kkm-restore-',
        suffix='.sqlite3',
        dir=database_path.parent,
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        _write_sqlite_copy(source_path, temporary_path)
        current_backups = create_database_backup()
        connections['default'].close()
        os.replace(temporary_path, database_path)
        os.chmod(database_path, 0o600)
    except Exception as exc:
        temporary_path.unlink(missing_ok=True)
        if isinstance(exc, DatabaseBackupError):
            raise
        raise DatabaseBackupError(f'Database restore failed: {exc}') from exc
    return current_backups
