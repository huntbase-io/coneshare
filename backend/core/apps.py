from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        """
        Connects signals for the core app.
        """
        # Import signals to connect them
        import core.signals

        from core.google_sso import log_configuration_warnings
        log_configuration_warnings()
