"""Local development. Never used on a server."""

from .base import *

DEBUG = True
SECRET_KEY = SECRET_KEY or "local-only"
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
FAKE_DELIVERS = True
CHAT_STARTS_PER_10_MIN = CHAT_STARTS_PER_DAY = 200  # trying the chat over and over
INSTALLED_APPS = [*INSTALLED_APPS, "django_migration_linter"]
