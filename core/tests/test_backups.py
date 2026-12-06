from io import StringIO
import sqlite3
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import OutputWrapper
from django.test import Client, override_settings

from core.backups import create_database_backup
from core.management.commands.restore_database import Command as RestoreDatabaseCommand
from core.models import AuditLog


@pytest.mark.django_db(transaction=True)
@override_settings(KKM_BACKUP_RETENTION_COUNT=2)
def test_backup_writes_secondary_copy_and_prunes_old_files(tmp_path):
    primary = tmp_path / 'primary'
    secondary = tmp_path / 'mounted-drive'
    database_path = tmp_path / 'database.sqlite3'
    _create_database(database_path)
    with override_settings(
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': str(database_path),
            },
        },
        KKM_BACKUP_DIR=primary,
        KKM_BACKUP_SECONDARY_DIR=secondary,
    ):
        backups = [create_database_backup() for _ in range(3)]

    assert len(list(primary.glob('kkm-salary-*.sqlite3'))) == 2
    assert len(list(secondary.glob('kkm-salary-*.sqlite3'))) == 2
    assert backups[-1][0].read_bytes() == backups[-1][1].read_bytes()
    assert backups[-1][0].stat().st_mode & 0o777 == 0o600


@pytest.mark.django_db(transaction=True)
def test_restore_prompts_and_makes_safety_backup(tmp_path):
    primary = tmp_path / 'backups'
    database_path = tmp_path / 'database.sqlite3'
    _create_database(database_path)
    with override_settings(
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': str(database_path),
            },
        },
        KKM_BACKUP_DIR=primary,
        KKM_BACKUP_SECONDARY_DIR=None,
        KKM_BACKUP_RETENTION_COUNT=5,
    ):
        backup_path = create_database_backup()[0]
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO markers (value) VALUES ('after-backup')",
            )
        output = StringIO()
        command = RestoreDatabaseCommand()
        command.stdin = StringIO('RESTORE\n')
        command.stdout = OutputWrapper(output)
        command.handle(backup_file=str(backup_path))

    assert 'Type RESTORE to continue' in output.getvalue()
    with sqlite3.connect(database_path) as connection:
        assert connection.execute('SELECT value FROM markers').fetchall() == [
            ('before-backup',),
        ]
    assert len(list(primary.glob('kkm-salary-*.sqlite3'))) == 2


def _create_database(path):
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE markers (value TEXT NOT NULL)')
        connection.execute(
            "INSERT INTO markers (value) VALUES ('before-backup')",
        )


@pytest.mark.django_db
def test_audit_admin_has_backup_button_for_admin_role(tmp_path):
    user = get_user_model().objects.create_user(
        username='backup-admin',
        is_staff=True,
    )
    user.account_profile.must_change_password = False
    user.account_profile.save(update_fields=('must_change_password',))
    admin_group, _created = Group.objects.get_or_create(name='Admin')
    user.groups.add(admin_group)
    client = Client()
    client.force_login(user)

    with override_settings(
        KKM_BACKUP_DIR=tmp_path,
        KKM_BACKUP_SECONDARY_DIR=None,
    ), patch('core.admin.create_database_backup', return_value=[tmp_path / 'backup']):
        response = client.get('/admin/core/auditlog/')
        assert b'Create database backup' in response.content
        response = client.post('/admin/core/auditlog/backup-database/')

    assert response.status_code == 302
    assert AuditLog.objects.filter(action='database.backup.created').exists()
