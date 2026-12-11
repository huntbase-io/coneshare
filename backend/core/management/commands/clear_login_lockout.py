from django.core.management.base import BaseCommand, CommandError

from core import login_protection


class Command(BaseCommand):
    help = "Clear the console sign-in backoff for one account (or all accounts with --all)."

    def add_arguments(self, parser):
        parser.add_argument('email', nargs='?', help='Account email address')
        parser.add_argument('--all', action='store_true', help='Clear every account')

    def handle(self, *args, **options):
        if options['all']:
            login_protection.clear(None)
            self.stdout.write(self.style.SUCCESS('Cleared sign-in backoff for all accounts.'))
            return
        email = options.get('email')
        if not email:
            raise CommandError('Give an email address or --all.')
        login_protection.clear(email)
        self.stdout.write(self.style.SUCCESS(f'Cleared sign-in backoff for {email}.'))
