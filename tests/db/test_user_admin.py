"""A4: an Admin manages people but cannot become, make or touch an owner."""

import pytest
from allauth.mfa.models import Authenticator
from django.contrib.auth.models import Group, Permission

from apps.accounts.models import User
from tests.conftest import PASSWORD, enrol

USERS = "/admin/accounts/user/"


def permission(codename):
    return Permission.objects.get(content_type__app_label="accounts", codename=codename)


def form_data(user, **changes):
    """What the change form posts for `user` as it is now, plus `changes`."""
    data = {
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "mobile": user.mobile,
        "sms_agreed_at": "",
        "groups": [group.pk for group in user.groups.all()],
        "is_active": "on" if user.is_active else "",
    }
    return data | changes


def snapshot(user):
    user = User.objects.get(pk=user.pk)
    return (
        user.email,
        user.password,
        user.is_superuser,
        user.is_staff,
        user.is_active,
        sorted(user.groups.values_list("name", flat=True)),
        sorted(user.user_permissions.values_list("codename", flat=True)),
    )


def escalation():
    return {
        "is_superuser": "on",
        "is_staff": "on",
        "user_permissions": [permission("disable_test_mode").pk],
    }


@pytest.mark.parametrize("target", ["someone else", "the Admin"])
def test_an_admin_cannot_grant_ownership_or_a_permission(client, sign_in, make_user, target):
    admin = sign_in("Admin")
    user = admin if target == "the Admin" else make_user("Staff")
    before = snapshot(user)
    response = client.post(f"{USERS}{user.pk}/change/", form_data(user, **escalation()))
    assert response.status_code == 302  # saved, with the extra fields ignored
    assert snapshot(user) == before
    assert not User.objects.get(pk=user.pk).has_perm("accounts.disable_test_mode")


def test_an_admin_cannot_add_an_owner(client, sign_in):
    sign_in("Admin")
    response = client.post(
        f"{USERS}add/",
        {
            "email": "new@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "groups": [Group.objects.get(name="Staff").pk],
            **escalation(),
        },
    )
    assert response.status_code == 302
    new = User.objects.get(email="new@example.com")
    assert (new.is_superuser, new.is_staff, new.user_permissions.count()) == (False, True, 0)


def test_an_admin_cannot_change_the_owner_or_their_password(client, sign_in, make_user):
    sign_in("Admin")
    owner = make_user("owner")
    before = snapshot(owner)
    change = f"{USERS}{owner.pk}/change/"

    page = client.get(change)  # may look
    assert page.status_code == 200
    assert owner.password.rsplit("$", 1)[-1] not in page.content.decode()

    data = form_data(owner, email="taken@example.com", is_active="", is_superuser="")
    assert client.post(change, data).status_code == 403
    password = {"password1": "another-long-password-1", "password2": "another-long-password-1"}
    assert client.get(f"{USERS}{owner.pk}/password/").status_code == 403
    assert client.post(f"{USERS}{owner.pk}/password/", password).status_code == 403
    assert snapshot(owner) == before


def test_an_admin_deletes_nobody(client, sign_in, make_user):
    sign_in("Admin")
    owner, staff = make_user("owner"), make_user("Staff")
    for user in (owner, staff):
        assert client.post(f"{USERS}{user.pk}/delete/", {"post": "yes"}).status_code == 403
    client.post(
        USERS,
        {"action": "delete_selected", "_selected_action": [owner.pk, staff.pk], "post": "yes"},
    )
    assert User.objects.count() == 3


def test_an_admin_offers_only_the_three_roles(client, sign_in, make_user):
    sign_in("Admin")
    staff = make_user("Staff")
    extra = Group.objects.create(name="Extra")
    before = snapshot(staff)
    response = client.post(f"{USERS}{staff.pk}/change/", form_data(staff, groups=[extra.pk]))
    assert response.status_code == 200  # the form comes back with an error
    assert snapshot(staff) == before


def test_an_admin_cannot_change_what_a_role_may_do(client, sign_in):
    sign_in("Admin")
    group = Group.objects.get(name="Admin")
    before = set(group.permissions.values_list("pk", flat=True))
    response = client.post(
        f"/admin/auth/group/{group.pk}/change/",
        {"name": "Admin", "permissions": [*before, permission("disable_test_mode").pk]},
    )
    assert response.status_code == 403
    assert set(group.permissions.values_list("pk", flat=True)) == before
    assert client.get("/admin/auth/group/add/").status_code == 403
    assert client.post(f"/admin/auth/group/{group.pk}/delete/", {"post": "yes"}).status_code == 403


def test_nobody_can_give_a_group_the_test_mode_permission(client, sign_in):
    sign_in("owner")
    group = Group.objects.get(name="Admin")
    response = client.post(
        f"/admin/auth/group/{group.pk}/change/",
        {"name": "Admin", "permissions": [permission("disable_test_mode").pk]},
    )
    assert response.status_code == 200  # "not one of the available choices"
    assert not group.permissions.filter(codename="disable_test_mode").exists()


def test_login_records_are_the_owners_alone(client, sign_in, make_user):
    other = make_user("Staff")
    secret = enrol(other)
    authenticator = Authenticator.objects.get(user=other, type=Authenticator.Type.TOTP)
    urls = [
        "/admin/account/emailaddress/",
        "/admin/mfa/authenticator/",
        f"/admin/mfa/authenticator/{authenticator.pk}/change/",
    ]
    sign_in("Admin")
    assert [client.get(url).status_code for url in urls] == [403, 403, 403]
    assert client.post(f"/admin/mfa/authenticator/{authenticator.pk}/delete/").status_code == 403

    sign_in("owner")
    pages = [client.get(url) for url in urls]
    assert [page.status_code for page in pages] == [200, 200, 200]
    assert secret not in pages[2].content.decode()


def test_the_role_decides_who_may_open_the_staff_screens(client, sign_in, make_user):
    sign_in("owner")
    staff = make_user("Staff")
    client.post(f"{USERS}{staff.pk}/change/", form_data(staff, groups=[]))
    assert User.objects.get(pk=staff.pk).is_staff is False
    manager = Group.objects.get(name="Manager").pk
    client.post(f"{USERS}{staff.pk}/change/", form_data(staff, groups=[manager]))
    assert User.objects.get(pk=staff.pk).is_staff is True
    client.post(f"{USERS}{staff.pk}/change/", form_data(staff, is_superuser="on"))
    assert User.objects.get(pk=staff.pk).is_superuser is True  # the owner may


def test_the_mobile_number_is_stored_normalised(client, sign_in, make_user):
    sign_in("Admin")
    staff = make_user("Staff")
    url = f"{USERS}{staff.pk}/change/"
    assert client.post(url, form_data(staff, mobile="+1 (904) 555-0100")).status_code == 302
    assert User.objects.get(pk=staff.pk).mobile == "+19045550100"
    for refused in ("800-555-0100", "555-0100", "904-555-0100 ext 4"):
        assert client.post(url, form_data(staff, mobile=refused)).status_code == 200
    assert User.objects.get(pk=staff.pk).mobile == "+19045550100"
