"""Local development. Never used on a server."""

from .base import *

DEBUG = True
SECRET_KEY = SECRET_KEY or "local-only"
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
FAKE_DELIVERS = True
