"""Production, and the containers on a laptop or in CI."""

from .base import *

_unset = [name for name in ("PROVIDER_SMS", "PROVIDER_EMAIL") if not env(name)]
if _unset:
    raise ImproperlyConfigured(f"Set {' and '.join(_unset)} to 'fake' or 'live'.")

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^healthz"]  # container healthchecks speak plain HTTP
SECURE_HSTS_SECONDS = 31536000
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
CSRF_TRUSTED_ORIGINS = [PUBLIC_BASE_URL]
# includeSubDomains and preload would bind the whole company domain; not ours to set.
SILENCED_SYSTEM_CHECKS = ["security.W005", "security.W021"]

DATA_UPLOAD_MAX_MEMORY_SIZE = 50 * 1024 * 1024  # Postmark inbound mail with attachments
ALLAUTH_TRUSTED_PROXY_COUNT = 1  # Caddy

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
    "dbbackup": {
        "BACKEND": "storages.backends.gcloud.GoogleCloudStorage",
        "OPTIONS": {"bucket_name": DUMP_BUCKET},
    },
}
