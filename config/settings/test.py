"""Tests and CI. The safety switches are fixed here, whatever the environment says."""

from cryptography.fernet import Fernet

from .base import *

SECRET_KEY = SECRET_KEY or "test-only-not-secret"
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]
FIELD_ENCRYPTION_KEYS = FIELD_ENCRYPTION_KEYS or [Fernet.generate_key().decode()]
PROVIDER_SMS = PROVIDER_EMAIL = PROVIDER_TOWBOOK = PROVIDER_MESSENGER = "fake"
FAKE_DELIVERS = True
FORCE_TEST_MODE = False  # tests exercise the database switch
TURNSTILE_SITE_KEY = TURNSTILE_HOSTNAME = ""
INSTALLED_APPS = [*INSTALLED_APPS, "django_migration_linter"]
# Fast hashing: many tests make users. Production keeps Django's default.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
# A code computed just before a 30 second boundary still passes just after it.
MFA_TOTP_TOLERANCE = 1
