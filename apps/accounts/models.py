from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.db import models
from django.db.models.functions import Lower


class UserManager(DjangoUserManager):
    """Users are identified by email address; there is no username."""

    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("An email address is required.")
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        if not (extra["is_staff"] and extra["is_superuser"]):
            raise ValueError("A superuser needs is_staff=True and is_superuser=True.")
        return self._create_user(email, password, **extra)

    def get_by_natural_key(self, email):
        return self.get(email__iexact=email)


class User(AbstractUser):
    username = None
    email = models.EmailField("email address", unique=True)
    mobile = models.CharField(max_length=16, blank=True)
    sms_agreed_at = models.DateField(
        "agreed to get texts on",
        null=True,
        blank=True,
        help_text="Date of the written agreement. Without it no texts are sent to this user.",
    )
    skipped_authenticator_at = models.DateTimeField(
        "skipped the authenticator app on", null=True, blank=True, editable=False
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta(AbstractUser.Meta):
        constraints = [models.UniqueConstraint(Lower("email"), name="user_email_ci_unique")]
        # backend.md section 7: who holds which is set by the groups (task A4).
        permissions = [
            ("run_import", "Can import contacts"),
            ("send_campaign", "Can send campaigns"),
            ("publish_flow", "Can publish chat flows"),
            ("manage_settings", "Can change portal settings"),
            ("manage_secrets", "Can change provider keys"),
            ("custom_recipient", "Can set a custom recipient on a flow action"),
            ("disable_test_mode", "Can turn off test mode and change the test list"),
        ]

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)
