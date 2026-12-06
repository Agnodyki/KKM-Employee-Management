from django.core.management.base import BaseCommand, CommandError

from core.backups import DatabaseBackupError, create_database_backup


class Command(BaseCommand):
    help = 'Create timestamped copies of the configured SQLite database.'

    def handle(self, *args, **options):
        try:
            backups = create_database_backup()
        except DatabaseBackupError as exc:
            raise CommandError(str(exc)) from exc
        for path in backups:
            self.stdout.write(self.style.SUCCESS(f'Backup created: {path}'))
