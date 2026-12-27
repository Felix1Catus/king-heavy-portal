"""Settings shared by dev, test and prod. platform.md section 3 lists the variables."""

import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.templatetags.static import static
from django.urls import reverse_lazy


def env(name, default=""):
    """The value of NAME, read from the file named by NAME_FILE when that is set."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        return Path(path).read_text().strip()
    return os.environ.get(name, default)


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


def database(url, password):
    """Django's database entry for a postgresql:// URL. `password` wins over the URL's."""
    parts = urlsplit(url)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parts.path.lstrip("/")),
        "USER": unquote(parts.username or ""),
        "PASSWORD": password or unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": str(parts.port or ""),
    }


def provider(name):
    value = env(name) or "fake"
    if value not in ("fake", "live"):
        raise ImproperlyConfigured(f"{name} must be 'fake' or 'live', not {value!r}")
    return value


BASE_DIR = Path(__file__).resolve().parents[2]

SECRET_KEY = env("DJANGO_SECRET_KEY")
FIELD_ENCRYPTION_KEYS = env_list("FIELD_ENCRYPTION_KEYS")  # newest first
DEBUG = False
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

# Safety switches. Both providers default to fake; test mode is forced unless "0".
PROVIDER_SMS = provider("PROVIDER_SMS")
PROVIDER_EMAIL = provider("PROVIDER_EMAIL")
# "live" lets the Towbook import sign in to app.towbook.com; "fake" answers with made-up people.
PROVIDER_TOWBOOK = provider("PROVIDER_TOWBOOK")
# "live" sends Messenger replies to Meta; "fake" keeps them on this server.
PROVIDER_MESSENGER = provider("PROVIDER_MESSENGER")
# Meta retires each Graph API version after about two years.
META_GRAPH_VERSION = env("META_GRAPH_VERSION") or "v27.0"
# Tries at signing in to Towbook, counted per person and per Towbook username.
ACCOUNT_RATE_LIMITS = {"towbook_sign_in": "5/15m/key,20/d/key"}
FORCE_TEST_MODE = env("FORCE_TEST_MODE", "1") != "0"
FAKE_DELIVERS = env("FAKE_DELIVERS") == "1"
# Offers by email stay blocked until the footer and unsubscribe exist (task D7).
MARKETING_EMAIL_ENABLED = True

INSTALLED_APPS = [
    "unfold",  # before the admin, whose site it replaces
    "unfold.contrib.import_export",  # before import_export, whose pages it restyles
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "auditlog",
    "import_export",
    "taggit",
    "procrastinate.contrib.django",
    "dbbackup",
    "apps.core",
    "apps.accounts",
    "apps.contacts",
    "apps.consent",
    "apps.imports",
    "apps.messaging",
    "apps.catalog",
    "apps.flows",
    "apps.chat",
    "apps.leads",
    "apps.inspections",
    "apps.messenger",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.core.csp.CSPMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "auditlog.middleware.AuditlogMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "apps.accounts.middleware.SecondCodeMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {"default": database(env("DATABASE_URL"), env("DB_PASSWORD"))}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Login is allauth's, by email. Nobody signs themselves up.
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "admin:index"
ACCOUNT_LOGOUT_REDIRECT_URL = "account_login"
ACCOUNT_ADAPTER = "apps.accounts.adapter.AccountAdapter"
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_EMAIL_VERIFICATION = "none"  # an Admin types the addresses
# The portal mails only its own people: no "you have no account" mail to whoever is typed in.
ACCOUNT_EMAIL_UNKNOWN_ACCOUNTS = False
# Safe with signup closed; without it an unverified EmailAddress row blocks the set-up page.
MFA_ALLOW_UNVERIFIED_EMAIL = True
MFA_TOTP_ISSUER = "King Heavy portal"

# Shared by every process, so that login limits count across them.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
    }
}

# Error reports show no posted value, search or file name.
DEFAULT_EXCEPTION_REPORTER_FILTER = "apps.core.reporting.MaskPost"
DEFAULT_EXCEPTION_REPORTER = "apps.core.reporting.Report"

# Postmark posts its reports and replies with this "user:password". Empty: they are refused.
ANYMAIL = {"WEBHOOK_SECRET": env("ANYMAIL_WEBHOOK_SECRET")}

# All of Django's mail goes through the test list; with PROVIDER_EMAIL=fake none of it leaves.
EMAIL_BACKEND = "apps.messaging.mail.GuardedEmailBackend"
# Who gets error mail. In test mode they too must be on the test list.
ADMINS = [("", address) for address in env_list("ADMIN_EMAILS")]

# Everything to the console (gcplogs on the server); errors also to ADMINS, without DEBUG.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "{levelname} {name}: {message}", "style": "{"}},
    "filters": {
        "no_debug": {"()": "django.utils.log.RequireDebugFalse"},
        "no_row_values": {"()": "apps.core.reporting.NoRowValues"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "plain",
            "filters": ["no_row_values"],
        },
        "error_mail": {
            "class": "apps.core.reporting.ErrorMail",
            "level": "ERROR",
            "filters": ["no_debug", "no_row_values"],
        },
    },
    "root": {"handlers": ["console", "error_mail"], "level": "INFO"},
    "loggers": {
        # Without this Django's own handlers would print and mail its errors a second time.
        "django": {"handlers": [], "level": "INFO"},
        # One line per registered task at every start.
        "procrastinate.blueprints": {"level": "WARNING"},
        "procrastinate.periodic": {"level": "WARNING"},
        # It logs each request's numbers and words at INFO.
        "twilio": {"level": "WARNING"},
    },
}

# Django refuses a post of more than 1,000 fields. Each phone or email row of the contact page posts
# 6 (its values and the ones it was shown with), so this holds about 490 rows.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 3_000

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"  # stored times are UTC; business rules use America/New_York
USE_I18N = True
USE_TZ = True

# The public chat (apps/chat). Turnstile is on only when a site key is set (here, or in the portal
# under Connect your accounts, which wins) and the secret key is saved under provider keys.
TURNSTILE_SITE_KEY = env("TURNSTILE_SITE_KEY")
TURNSTILE_HOSTNAME = env("TURNSTILE_HOSTNAME")
TURNSTILE_ACTION = env("TURNSTILE_ACTION", "chat-start")
CHAT_STARTS_PER_10_MIN = int(env("CHAT_STARTS_PER_10_MIN", "5"))  # per visitor address
CHAT_STARTS_PER_DAY = int(env("CHAT_STARTS_PER_DAY", "30"))  # per visitor address
CHAT_EVENTS_PER_MINUTE = 60  # per chat
CHAT_FAILURES_PER_SESSION = 20  # refused answers before a chat offers the phone only
CHAT_SESSIONS_PER_PHONE_DAY = 5  # chats that may give one phone number
CHAT_LINES_PER_SESSION = 300  # transcript lines before a chat offers the phone only

# Proxies of our own in front of the app, whose X-Forwarded-For entry can be trusted.
ALLAUTH_TRUSTED_PROXY_COUNT = 0

AUDITLOG_DISABLE_ON_RAW_SAVE = True  # loading data is not a change somebody made

UNFOLD = {
    "SITE_TITLE": "King Heavy portal",
    "SITE_HEADER": "King Heavy Equipment",
    "SITE_URL": None,  # no public site to "view"
    "ENVIRONMENT": "apps.core.admin.environment",
    # The home page and the sidebar: apps/core/navigation.py.
    "DASHBOARD_CALLBACK": "apps.core.navigation.dashboard",
    "SIDEBAR": {
        "navigation": "apps.core.navigation.sidebar",
        "show_all_applications": False,
    },
    "STYLES": [lambda request: static("portal/portal.css")],
    # The account menu. Naming any link here replaces Unfold's own "Change password".
    "ACCOUNT": {
        "navigation": [
            {
                "title": "Two-factor authentication",
                "link": reverse_lazy("mfa_index"),
            },
            {"title": "Change password", "link": reverse_lazy("admin:password_change")},
        ]
    },
}

# Backups (platform.md sections 8 and 9). The server sets these; elsewhere nothing is dumped.
BACKUP_CHECK = env("BACKUP_CHECK") == "1"  # turns /healthz/backup on
DUMP_BUCKET = env("DUMP_BUCKET")
DBBACKUP_GPG_RECIPIENT = env("BACKUP_GPG_RECIPIENT")  # the owner's public key, in the image
DBBACKUP_GPG_ALWAYS_TRUST = True
DBBACKUP_HOSTNAME = "portal"  # in the file name, instead of the container's random one
DBBACKUP_SEND_EMAIL = False  # its own error mail is HTML with local variables; ours is enough

# A worker silent this long is taken for dead, and its jobs are given to another.
STALLED_SECONDS = 60
HEARTBEAT_URL = env("HEARTBEAT_URL")  # optional; fetched after each heartbeat

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = BASE_DIR / "media"  # uploads; no URL serves it
