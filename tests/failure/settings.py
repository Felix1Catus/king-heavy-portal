"""The test settings, plus the tasks that only a worker process started by a test needs."""

import os

from config.settings.test import *  # noqa: F403

MEDIA_ROOT = os.environ.get("TEST_MEDIA_ROOT", MEDIA_ROOT)  # noqa: F405
PROCRASTINATE_IMPORT_PATHS = ["tests.failure.tasks"]
