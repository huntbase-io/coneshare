from django.core.management.base import BaseCommand, CommandError

from core.models import ExternalIdentity


class Command(BaseCommand):
    help = (
        "Remove the Google account binding for a console user (by email), so the "
        "next Google sign-in for that email binds afresh. Use when a user's Google "
        "account was legitimately re-created."
    )

    def add_arguments(self, parser):
        parser.add_argument('email')

    def handle(self, *args, **options):
        deleted, _ = ExternalIdentity.objects.filter(
            provider=ExternalIdentity.PROVIDER_GOOGLE, user__email__iexact=options['email']
        ).delete()
        if not deleted:
            raise CommandError(f"No Google binding found for {options['email']}")
        self.stdout.write(self.style.SUCCESS(f"Removed Google binding for {options['email']}"))
