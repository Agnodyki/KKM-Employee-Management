from django.core.management.base import BaseCommand

from core.roles import configure_default_roles


class Command(BaseCommand):
    help = 'Create the default Admin, Officer, Viewer, and Employee role groups.'

    def handle(self, *args, **options):
        configure_default_roles()
        self.stdout.write(self.style.SUCCESS('Default role groups are ready.'))
