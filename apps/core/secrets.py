"""Provider keys, encrypted with FIELD_ENCRYPTION_KEYS (backend.md section 11).

The first key encrypts and any of them decrypts. A stored value that none of them opens raises
cryptography.fernet.InvalidToken.
"""

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from .models import Secret


@sensitive_variables()
def _keys():
    if not settings.FIELD_ENCRYPTION_KEYS:
        raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS is not set")
    return MultiFernet([Fernet(key) for key in settings.FIELD_ENCRYPTION_KEYS])


@sensitive_variables()
def encrypt(value):
    return _keys().encrypt(value.encode())


@sensitive_variables()
def decrypt(token):
    """What encrypt() was given."""
    return _keys().decrypt(bytes(token)).decode()


@sensitive_variables()
def get(name):
    """The key saved as `name`, or None when none has been."""
    row = Secret.objects.filter(name=name).first()
    if row is None:
        return None
    return _keys().decrypt(bytes(row.ciphertext)).decode()


@transaction.atomic
def rotate():
    """Encrypt every stored key again with the newest encryption key, all or none.

    Returns how many. "Saved at" and "saved by" stay: the key itself has not changed.
    """
    keys = _keys()
    rows = list(Secret.objects.select_for_update())
    for row in rows:
        row.ciphertext = keys.rotate(bytes(row.ciphertext))
        row.save(update_fields=["ciphertext"])
    return len(rows)
