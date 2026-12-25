"""The test settings, plus the tasks that only a worker process started by a test needs."""

from config.settings.test import *  # noqa: F403

PROCRASTINATE_IMPORT_PATHS = ["tests.failure.tasks"]
