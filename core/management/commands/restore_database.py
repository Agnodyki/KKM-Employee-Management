from django.core.management.base import BaseCommand, CommandError

from core.backups import (
    DatabaseBackupError,
    restore_database_backup,
)


class Command(BaseCommand):
    help = 'Restore a SQLite database from a backup after creating a safety backup.'

    def add_arguments(self, parser):
        parser.add_argument('backup_file')

    def handle(self, *args, **options):
        backup_file = options['backup_file']
        self.stdout.write(
            f'This replaces the live database with {backup_file}. '
            'A backup of the current database will be made first.',
        )
        self.stdout.write('Type RESTORE to continue: ', ending='')
        confirmation = self.stdin.readline().strip()
        if confirmation != 'RESTORE':
            raise CommandError('Restore cancelled; no database was changed.')
        try:
            safety_backups = restore_database_backup(backup_file)
        except DatabaseBackupError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS('Database restored successfully.'))
        for path in safety_backups:
            self.stdout.write(f'Current database safety copy: {path}')
