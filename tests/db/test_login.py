"""A4: login by email, the second code, lockout and closed signup."""

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.utils import is_mfa_enabled
from django.core.cache import cache

from apps.accounts.models import User
from tests.conftest import PASSWORD, enrol, totp_code

LOGIN = "/accounts/login/"
SET_UP = "/accounts/2fa/totp/activate/"


@pytest.fixture(autouse=True)
def _fresh_limits(db):
    cache.clear()  # login limits live in the database cache


def log_in(client, user, password=PASSWORD):
    return client.post(
        f"{LOGIN}?next=/admin/", {"login": user.email, "password": password}, follow=True
    )


def logged_in(client):
    return "_auth_user_id" in client.session


@pytest.mark.parametrize("role", ["owner", "Admin", "Manager"])
def test_without_a_second_code_login_leads_to_setting_one_up(client, make_user, role):
    user = make_user(role)
    EmailAddress.objects.create(user=user, email=user.email, verified=False, primary=True)

    response = client.get("/admin/", follow=True)
    assert response.redirect_chain[-1][0] == f"{LOGIN}?next=%2Fadmin%2F"

    # allauth asks for the password once more before the set-up page. No loop.
    again = f"/accounts/reauthenticate/?next={SET_UP.replace('/', '%2F')}"
    response = log_in(client, user)
    assert response.redirect_chain == [("/admin/", 302), (SET_UP, 302), (again, 302)]
    assert response.status_code == 200
    response = client.post(again, {"password": PASSWORD}, follow=True)
    assert response.redirect_chain == [(SET_UP, 302)]
    assert response.status_code == 200

    secret = response.context["form"].secret
    response = client.post(SET_UP, {"code": totp_code(secret)}, follow=True)
    assert response.status_code == 200  # the recovery codes
    assert is_mfa_enabled(user)
    assert client.get("/admin/").status_code == 200


def test_nothing_in_the_admin_can_be_posted_before_the_second_code(client, make_user):
    client.force_login(make_user("Admin"))
    response = client.post(
        "/admin/accounts/user/add/",
        {"email": "new@example.com", "password1": PASSWORD, "password2": PASSWORD},
    )
    assert response["Location"] == SET_UP
    assert not User.objects.filter(email="new@example.com").exists()


def test_staff_need_no_second_code(client, make_user):
    response = log_in(client, make_user("Staff"))
    assert response.redirect_chain == [("/admin/", 302)]
    assert response.status_code == 200


def test_with_a_second_code_the_password_alone_does_not_sign_in(client, make_user):
    user = make_user("Admin")
    secret = enrol(user)
    response = log_in(client, user)
    code_step = response.redirect_chain[-1][0]
    assert code_step.startswith("/accounts/2fa/authenticate/")
    assert not logged_in(client)
    assert client.get("/admin/").status_code == 302

    wrong = f"{(int(totp_code(secret)) + 1) % 1_000_000:06}"
    assert client.post(code_step, {"code": wrong}).status_code == 200
    assert not logged_in(client)

    response = client.post(code_step, {"code": totp_code(secret)}, follow=True)
    assert response.redirect_chain[-1][0] == "/admin/"
    assert response.status_code == 200
    assert logged_in(client)


def test_repeated_bad_passwords_lock_the_account_out(client, make_user, settings):
    assert settings.CACHES["default"]["BACKEND"].endswith("DatabaseCache")
    user = make_user("Staff")
    for _ in range(5):
        log_in(client, user, "wrong-password")
    response = log_in(client, user)  # the right password, too late
    assert not logged_in(client)
    assert "Too many failed login attempts" in response.content.decode()

    other = make_user("Staff", "other@example.com")  # only that account is locked
    log_in(client, other)
    assert logged_in(client)


def test_signup_is_closed(client):
    response = client.get("/accounts/signup/")
    assert "account/signup_closed.html" in [t.name for t in response.templates]
    client.post(
        "/accounts/signup/",
        {"email": "new@example.com", "password1": PASSWORD, "password2": PASSWORD},
    )
    assert not User.objects.exists()
    assert not logged_in(client)


def test_the_admin_has_no_password_form_of_its_own(client, make_user):
    user = make_user("Staff")
    response = client.post("/admin/login/", {"username": user.email, "password": PASSWORD})
    assert response["Location"].startswith(f"{LOGIN}?next=")
    assert not logged_in(client)


def test_no_sign_in_page_offers_what_is_closed(client, sign_in):
    visitor = client.get("/accounts/login/").content.decode()
    assert "sign up" not in visitor.lower()
    assert "/accounts/password/reset/" in visitor

    sign_in("Admin")
    page = client.get("/accounts/password/change/").content.decode()
    assert "/accounts/email/" not in page  # it answers 404 (config/urls.py)
    assert "/accounts/2fa/" in page
    assert "/accounts/logout/" in page
