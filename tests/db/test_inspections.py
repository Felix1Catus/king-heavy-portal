"""The driver's return inspection: what it asks for, who may see it and what it keeps.

Every serial number here is made up.
"""

from datetime import UTC, datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Attachment, Equipment
from apps.core.models import ActivityEvent
from apps.inspections import services, views
from apps.inspections.models import AttachmentUnit, Inspection, Photo, Unit
from tests.conftest import PASSWORD, jpeg

pytestmark = pytest.mark.django_db

ZONE = ZoneInfo("America/New_York")
ALWAYS = ("sticker", "plate", "front", "back", "left", "right", "fuel", "meter")


@pytest.fixture
def register():
    machine = Unit.objects.create(
        number=3, serial="fake 317g 003", equipment=Equipment.objects.get(code="317g")
    )
    hammer = AttachmentUnit.objects.create(
        number=4, serial="FAKEATT004", attachment=Attachment.objects.get(code="hammer")
    )
    unnamed = AttachmentUnit.objects.create(number=9)
    return machine, hammer, unnamed


@pytest.fixture
def driver(sign_in):
    return sign_in("Driver")


def start(client, register, *attachments, **data):
    machine = register[0]
    response = client.post(
        "/inspect/new/",
        {"return_call": "#555", "unit": machine.pk, "attachments": attachments, **data},
    )
    assert response.status_code == 302, response.context["form"].errors
    return Inspection.objects.get(pk=response["Location"].split("/")[2])


def take(client, inspection, *keys, image=None):
    for key in keys:
        response = client.post(
            f"/inspect/{inspection.pk}/photos/", {"key": key, "image": image or jpeg()}
        )
        assert response.status_code == 200, (key, response.content)
    return response


def an_hour_ago():
    return (timezone.localtime(timezone.now(), ZONE) - timedelta(hours=1)).strftime(
        "%Y-%m-%dT%H:%M"
    )


def answers(**changes):
    return {
        "action": "submit",
        "unit_matches": "yes",
        "fuel": "6",
        "fuel_at_delivery": "8",
        "meter_hours": "120.5",
        "meter_at_delivery": "112.0",
        "cleanliness": "clean",
        "condition": "ok",
        "returned_at": an_hour_ago(),
        "location": "Yard",
        **changes,
    }


def submit(client, inspection, data):
    """What the driver sees after pressing Submit."""
    return client.post(f"/inspect/{inspection.pk}/", data, follow=True)


def errors(response):
    return response.context["form"].errors


def test_a_driver_signs_in_and_lands_on_the_returns_page(client, make_user):
    user = make_user("Driver")
    response = client.post(
        "/accounts/login/", {"login": user.email, "password": PASSWORD}, follow=True
    )
    assert response.request["PATH_INFO"] == "/inspect/"
    assert "New return inspection" in response.content.decode()


def test_a_whole_return(client, driver, register):
    machine, hammer, unnamed = register
    inspection = start(client, register, hammer.pk)
    assert (inspection.return_call, inspection.driver, machine.serial) == (
        "555",
        driver,
        "FAKE317G003",
    )
    page = client.get(f"/inspect/{inspection.pk}/").content.decode()
    assert "FAKE317G003" in page
    assert "Do the attachments match the list?" in page

    take(client, inspection, *ALWAYS, f"attachment-{hammer.pk}")
    response = client.post(f"/inspect/{inspection.pk}/", answers(attachments_match="yes"))
    assert response.status_code == 302

    inspection.refresh_from_db()
    assert inspection.status == "submitted"
    assert inspection.submitted_at
    assert str(inspection.meter_hours) == "120.5"
    assert inspection.fuel == 6
    logged = ActivityEvent.objects.get(verb="inspection.submitted")
    assert (logged.actor, logged.data) == (driver, {"return_call": "555"})

    page = client.get(f"/inspect/{inspection.pk}/").content.decode()
    assert "Inspection hold" in page
    assert "Status: RETURNED / INSPECTION HOLD | Unit # / serial: #3 / FAKE317G003" in page
    assert "#317g-skid-steer" in page
    assert page.count("<figure>") == 9


def test_a_submitted_inspection_cannot_be_changed(client, driver, register):
    inspection = start(client, register)
    take(client, inspection, *ALWAYS)
    client.post(f"/inspect/{inspection.pk}/", answers())
    photo = inspection.photos.first()
    base = f"/inspect/{inspection.pk}"

    assert client.post(f"{base}/save/", answers(location="Elsewhere")).status_code == 404
    assert client.post(f"{base}/photos/", {"delete": photo.pk}).status_code == 404
    assert client.post(f"{base}/photos/", {"key": "front", "image": jpeg()}).status_code == 404
    assert client.get(f"{base}/machine/").status_code == 404
    response = client.post(
        f"{base}/", answers(location="Elsewhere", delete_photo=photo.pk, **{"photo-front": jpeg()})
    )
    assert response.status_code == 200
    inspection.refresh_from_db()
    assert inspection.location == "Yard"
    assert inspection.photos.count() == 8
    with pytest.raises(services.Refused):
        services.add_photo(inspection, "front", jpeg())


def test_submitting_needs_the_whole_checklist(client, driver, register):
    inspection = start(client, register, register[1].pk)
    response = submit(client, inspection, {"action": "submit"})
    assert set(errors(response)) == {
        "unit_matches",
        "attachments_match",
        "fuel",
        "meter_hours",
        "cleanliness",
        "condition",
        "returned_at",
        "location",
        "__all__",
    }
    (missing,) = errors(response)["__all__"]
    assert missing == (
        "Photos still to take: Sticker number, Serial plate, Front, Back, Left side, Right side, "
        "Fuel gauge, Hour meter, Attachment #4."
    )
    assert Inspection.objects.get().status == "draft"


def test_damage_and_dirt_need_their_photos(client, driver, register):
    inspection = start(client, register)
    take(client, inspection, *ALWAYS)
    said = answers(cleanliness="dirty", condition="damage")
    response = submit(client, inspection, said)
    assert set(errors(response)) == {"damage_note", "__all__"}
    assert errors(response)["__all__"] == ["Photos still to take: The dirt, The damage."]

    take(client, inspection, "dirt", "damage", "damage")
    submit(client, inspection, said | {"damage_note": "Cracked glass"})
    assert Inspection.objects.get().status == "submitted"
    assert inspection.photos.filter(slot="damage").count() == 2


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"returned_at": "2099-01-01T10:00"}, "returned_at"),
        ({"meter_hours": "100"}, "meter_hours"),
        ({"meter_hours": "-1"}, "meter_hours"),
        ({"meter_hours": "many"}, "meter_hours"),
        ({"fuel": "9"}, "fuel"),
    ],
)
def test_values_that_cannot_be_right(client, driver, register, changes, field):
    inspection = start(client, register)
    take(client, inspection, *ALWAYS)
    response = submit(client, inspection, answers(**changes))
    assert field in errors(response)
    assert Inspection.objects.get().status == "draft"


def test_reloading_after_a_refused_submit_sends_nothing_again(client, driver, register):
    inspection = start(client, register)
    url = f"/inspect/{inspection.pk}/"
    response = client.post(url, answers(location="Old place"))
    assert (response.status_code, response["Location"]) == (302, url)
    assert "Old place" in client.get(url).content.decode()

    # Corrected since, then the page is reloaded: it shows what is saved, and saves nothing.
    client.post(f"{url}save/", {"location": "New place"})
    page = client.get(url).content.decode()
    assert 'value="New place"' in page
    assert "Not submitted yet" not in page
    assert Inspection.objects.get().location == "New place"


def test_what_is_typed_is_saved_before_it_is_complete(client, driver, register):
    inspection = start(client, register)
    url = f"/inspect/{inspection.pk}/save/"
    assert client.post(url, {"fuel": "4", "location": "Gate 2"}).status_code == 204
    # A value that cannot be read leaves what was there, the rest is kept, and it is said.
    response = client.post(url, {"fuel": "4", "location": "Gate 3", "meter_hours": "12.55"})
    assert response.status_code == 200
    assert response.content.decode().startswith("Hour meter now: ")

    inspection.refresh_from_db()
    assert (inspection.fuel, inspection.location, inspection.meter_hours) == (4, "Gate 3", None)
    assert 'value="Gate 3"' in client.get(f"/inspect/{inspection.pk}/").content.decode()


def test_only_what_is_sent_is_written(client, driver, register):
    inspection = start(client, register)
    url = f"/inspect/{inspection.pk}/save/"
    client.post(url, {"fuel": "4", "location": "Gate 2"})
    client.post(url, {"notes": "keys in the cab"})
    inspection.refresh_from_db()
    kept = (inspection.fuel, inspection.location, inspection.notes)
    assert kept == (4, "Gate 2", "keys in the cab")


def test_a_line_break_in_a_text_box_counts_as_one_character(client, driver, register):
    inspection = start(client, register)
    typed = "a\r\n" * 500  # 1,000 characters to the driver, 1,500 as a browser sends them
    response = client.post(f"/inspect/{inspection.pk}/save/", {"notes": typed})
    assert response.status_code == 204
    inspection.refresh_from_db()
    assert inspection.notes == ("a\n" * 500).strip()


def test_the_save_button_says_what_it_could_not_keep(client, driver, register):
    inspection = start(client, register)
    page = submit(client, inspection, {"action": "save", "meter_hours": "-1", "location": "Yard"})
    assert "Not saved. Hour meter now: " in page.content.decode()
    inspection.refresh_from_db()
    assert (inspection.location, inspection.meter_hours) == ("Yard", None)


def test_save_and_finish_later(client, driver, register):
    inspection = start(client, register)
    response = client.post(
        f"/inspect/{inspection.pk}/",
        {"action": "save", "location": "Yard", "photo-front": jpeg(), "photo-damage": jpeg()},
        follow=True,
    )
    assert "Saved. Finish it when you are ready." in response.content.decode()
    assert sorted(inspection.photos.values_list("slot", flat=True)) == ["damage", "front"]
    assert "Not submitted yet" in client.get("/inspect/").content.decode()


def test_starting_the_same_return_twice_gives_the_same_draft(client, driver, register):
    first = start(client, register)
    assert start(client, register) == first
    assert Inspection.objects.count() == 1


def test_choices_made_on_a_second_start_are_not_dropped_silently(client, driver, register):
    first = start(client, register)
    response = client.post(
        "/inspect/new/",
        {"return_call": "555", "unit": register[0].pk, "attachments_missing": "#7 bucket"},
        follow=True,
    )
    assert response.request["PATH_INFO"] == f"/inspect/{first.pk}/machine/"
    assert "what you just chose was not saved" in response.content.decode()
    first.refresh_from_db()
    assert (Inspection.objects.count(), first.attachments_missing) == (1, "")


def test_step_one_cannot_undo_a_submit_that_arrives_meanwhile(
    client, driver, register, monkeypatch
):
    inspection = start(client, register)
    real = views.own_draft

    def submitted_meanwhile(request, pk):
        found = real(request, pk)
        Inspection.objects.filter(pk=pk).update(status="submitted", location="Yard")
        return found

    monkeypatch.setattr(views, "own_draft", submitted_meanwhile)
    response = client.post(
        f"/inspect/{inspection.pk}/machine/", {"return_call": "999", "unit": register[0].pk}
    )
    assert response.status_code == 404
    inspection.refresh_from_db()
    kept = (inspection.status, inspection.return_call, inspection.location)
    assert kept == ("submitted", "555", "Yard")


def test_a_second_inspection_of_a_return_is_allowed_and_said(client, driver, register):
    inspection = start(client, register)
    take(client, inspection, *ALWAYS)
    client.post(f"/inspect/{inspection.pk}/", answers())
    again = start(client, register)
    assert again != inspection
    page = client.get(f"/inspect/{again.pk}/").content.decode()
    assert "was already submitted" in page


def test_a_machine_outside_the_register(client, driver, register):
    inspection = start(client, register, unit="", unit_other="12")
    take(client, inspection, *ALWAYS)
    page = client.get(f"/inspect/{inspection.pk}/").content.decode()
    assert "not in the register: call dispatch" in page
    assert "Do the sticker number" not in page
    said = answers(unit_matches="yes")
    assert set(errors(submit(client, inspection, said))) == {"serial_seen"}

    page = submit(client, inspection, said | {"serial_seen": "abc 123"}).content.decode()
    inspection.refresh_from_db()
    assert (inspection.unit_matches, inspection.serial_seen) == ("", "ABC123")
    assert services.concerns(inspection) == [
        "The machine is not in the register",
        "Less fuel than at delivery",
    ]
    message = services.discord_message(inspection, ZONE)
    assert "#12 / ABC123 (plate; not in the register)" in message
    assert "Sticker match: not checked (not in register)" in message
    assert "Call dispatch now:</strong> the machine is not in the register." in page


def test_a_mismatch_asks_for_the_plate_and_says_so(client, driver, register):
    machine, hammer, unnamed = register
    inspection = start(
        client, register, hammer.pk, attachments_missing="#7 bucket", attachments_other="#2 forks"
    )
    take(client, inspection, *ALWAYS, f"attachment-{hammer.pk}")
    said = answers(unit_matches="no", attachments_match="no")
    assert set(errors(submit(client, inspection, said))) == {"serial_seen"}

    page = submit(client, inspection, said | {"serial_seen": "other1"}).content.decode()
    message = services.discord_message(Inspection.objects.get(), ZONE)
    assert "#3 / FAKE317G003 (plate reads OTHER1)" in message
    assert "#4 / FAKEATT004; not in register: #2 forks; MISSING: #7 bucket |" in message
    assert "Sticker match: NO (machine and attachments)" in message
    urgent = (
        "the sticker number and serial plate do not match, an attachment does not match the "
        "register, an attachment is missing, an attachment is not in the register"
    )
    assert f"call dispatch ({urgent}), then check hours and refund" in message
    assert f"Call dispatch now:</strong> {urgent}." in page


def test_an_attachment_mismatch_alone_is_not_a_match(client, driver, register):
    inspection = start(client, register, register[1].pk)
    take(client, inspection, *ALWAYS, f"attachment-{register[1].pk}")
    submit(client, inspection, answers(attachments_match="no"))
    message = services.discord_message(Inspection.objects.get(), ZONE)
    assert "Sticker match: NO (attachments)" in message


def test_the_plate_is_forgotten_once_it_matches(client, driver, register):
    inspection = start(client, register)
    take(client, inspection, *ALWAYS)
    submit(client, inspection, answers(serial_seen="TYPED"))
    assert Inspection.objects.get().serial_seen == ""


def test_a_later_edit_of_the_register_does_not_rewrite_the_record(client, driver, register):
    machine, hammer, unnamed = register
    inspection = start(client, register, hammer.pk)
    take(client, inspection, *ALWAYS, f"attachment-{hammer.pk}")
    submit(client, inspection, answers(attachments_match="yes"))
    before = services.discord_message(Inspection.objects.get(), ZONE)

    Unit.objects.filter(pk=machine.pk).update(
        serial="CHANGED", number=30, equipment=Equipment.objects.get(code="35p")
    )
    AttachmentUnit.objects.filter(pk=hammer.pk).update(serial="", number=40, attachment=None)
    driver.first_name = "Renamed"
    driver.save()

    inspection = Inspection.objects.get()
    assert services.discord_message(inspection, ZONE) == before
    assert inspection.unit_label == "#3 317G"
    assert services.channel(inspection) == "#317g-skid-steer"
    page = client.get(f"/inspect/{inspection.pk}/").content.decode()
    assert "#4 Hydraulic hammer, serial FAKEATT004" in page
    assert "Attachment sticker and serial #4" in page
    assert "CHANGED" not in page
    assert "Renamed" not in page


@pytest.mark.parametrize("data", [{"unit": ""}, {"unit_other": "12"}])
def test_the_machine_is_chosen_or_typed_not_both(client, driver, register, data):
    response = client.post("/inspect/new/", {"return_call": "1", "unit": register[0].pk, **data})
    assert response.status_code == 200
    assert response.context["form"].errors
    assert not Inspection.objects.exists()


def test_changing_the_machine_drops_the_answers_about_the_old_one(
    client, driver, register, django_capture_on_commit_callbacks
):
    machine, hammer, unnamed = register
    inspection = start(client, register, hammer.pk)
    take(client, inspection, "front", f"attachment-{hammer.pk}")
    client.post(
        f"/inspect/{inspection.pk}/save/", {"unit_matches": "yes", "attachments_match": "yes"}
    )
    gone = inspection.photos.get(slot="attachment")

    with django_capture_on_commit_callbacks(execute=True):
        client.post(
            f"/inspect/{inspection.pk}/machine/",
            {"return_call": "555", "unit_other": "7", "attachments": [unnamed.pk]},
        )

    inspection.refresh_from_db()
    assert (inspection.unit, inspection.unit_matches, inspection.attachments_match) == (
        None,
        "",
        "",
    )
    assert list(inspection.photos.values_list("slot", flat=True)) == ["front"]
    assert not gone.image.storage.exists(gone.image.name)


def test_a_photo_is_turned_upright_made_smaller_and_stripped(client, driver, register):
    exif = Image.Exif()
    exif[0x0112] = 6  # held sideways
    exif[0x010F] = "PhoneMaker"
    exif[0x8825] = {1: "N", 2: (30.0, 19.0, 0.0)}  # where it was taken
    inspection = start(client, register)
    take(client, inspection, "front", image=jpeg(4000, 3000, exif=exif))

    with inspection.photos.get().image.open("rb") as file:
        data = file.read()
    stored = Image.open(BytesIO(data))
    assert (stored.format, stored.size) == ("JPEG", (1500, 2000))
    assert not stored.getexif()
    assert b"PhoneMaker" not in data


@pytest.mark.parametrize(
    ("upload", "said"),
    [
        (lambda: SimpleUploadedFile("a.jpg", b"<script>alert(1)</script>"), "could not be read"),
        (lambda: SimpleUploadedFile("a.jpg", jpeg().read()[:200]), "could not be read"),
        (lambda: jpeg(kind="GIF"), "could not be read"),
        (lambda: jpeg(kind="WEBP"), "could not be read"),
    ],
)
def test_what_is_not_a_photo_is_refused(client, driver, register, upload, said):
    inspection = start(client, register)
    response = client.post(f"/inspect/{inspection.pk}/photos/", {"key": "front", "image": upload()})
    assert response.status_code == 400
    assert said in response.content.decode()
    assert response["Content-Type"].startswith("text/plain")
    assert not Photo.objects.exists()


@pytest.mark.parametrize(("limit", "value"), [("MAX_BYTES", 100), ("MAX_PIXELS", {"JPEG": 100})])
def test_a_photo_too_large_is_refused(client, driver, register, monkeypatch, limit, value):
    monkeypatch.setattr(services, limit, value)
    inspection = start(client, register)
    response = client.post(f"/inspect/{inspection.pk}/photos/", {"key": "front", "image": jpeg()})
    assert response.status_code == 400
    assert b"too large" in response.content


def test_a_huge_picture_in_a_tiny_file_is_refused_unread(client, driver, register):
    inspection = start(client, register)
    bomb = jpeg(5000, 4000, kind="PNG")  # 20 MP in a few tens of kilobytes
    assert bomb.size < 200_000
    response = client.post(f"/inspect/{inspection.pk}/photos/", {"key": "front", "image": bomb})
    assert response.status_code == 400
    assert b"too large" in response.content


@pytest.mark.parametrize(
    "value", ["\u00b2", "9" * 5000, "99999999999999999999", "-1", "1.5", "abc"]
)
def test_an_id_that_is_no_id_is_not_an_error(client, driver, register, sign_in, value):
    inspection = start(client, register, register[1].pk)
    url = f"/inspect/{inspection.pk}/"
    photos = f"{url}photos/"
    assert client.post(photos, {"key": "front", "delete": value}).status_code == 200
    assert client.post(photos, {"key": f"attachment-{value}"}).status_code == 400
    assert client.post(url, {"delete_photo": value, "action": "save"}).status_code == 302
    sign_in("Staff")
    admin = f"/admin/inspections/inspection/{value}/change/"
    assert client.get(admin, follow=True).status_code == 404


@pytest.mark.parametrize("key", ["", "roof", "front-1", "attachment", "attachment-999999", "x-y"])
def test_an_unknown_photo_slot_is_refused(client, driver, register, key):
    inspection = start(client, register, register[1].pk)
    response = client.post(f"/inspect/{inspection.pk}/photos/", {"key": key, "image": jpeg()})
    assert response.status_code == 400
    assert not Photo.objects.exists()


def test_an_attachment_not_on_the_inspection_takes_no_photo(client, driver, register):
    inspection = start(client, register, register[1].pk)
    response = client.post(
        f"/inspect/{inspection.pk}/photos/",
        {"key": f"attachment-{register[2].pk}", "image": jpeg()},
    )
    assert response.status_code == 400


def test_a_retake_replaces_and_remove_removes(
    client, driver, register, django_capture_on_commit_callbacks
):
    inspection = start(client, register)
    take(client, inspection, "front")
    first = inspection.photos.get()
    with django_capture_on_commit_callbacks(execute=True):
        take(client, inspection, "front")
    second = inspection.photos.get()
    assert second.pk != first.pk
    assert not first.image.storage.exists(first.image.name)

    remove = {"key": "front", "delete": second.pk}
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"/inspect/{inspection.pk}/photos/", remove)
    assert not inspection.photos.exists()
    for file in (second.image, second.thumbnail):
        assert not file.storage.exists(file.name)
    # A second tap, or a Remove that a retake overtook, is not an error.
    assert client.post(f"/inspect/{inspection.pk}/photos/", remove).status_code == 200


def test_the_page_shows_small_copies(client, driver, register):
    inspection = start(client, register)
    take(client, inspection, "front", image=jpeg(4000, 3000))
    photo = inspection.photos.get()
    url = f"/inspect/photo/{photo.pk}/"
    assert f'src="{url}?small"' in client.get(f"/inspect/{inspection.pk}/").content.decode()
    small = Image.open(BytesIO(b"".join(client.get(f"{url}?small").streaming_content)))
    full = Image.open(BytesIO(b"".join(client.get(url).streaming_content)))
    assert (small.size, full.size) == ((400, 300), (2000, 1500))


def test_an_attachment_takes_sticker_and_serial_photos(client, driver, register):
    hammer = register[1]
    inspection = start(client, register, hammer.pk)
    take(client, inspection, f"attachment-{hammer.pk}", f"attachment-{hammer.pk}")
    assert inspection.photos.count() == 2


def test_the_form_reads_only_so_many_photos_at_once(client, driver, register, monkeypatch):
    monkeypatch.setattr(views, "PER_POST", 3)
    inspection = start(client, register)
    response = client.post(
        f"/inspect/{inspection.pk}/",
        {
            "action": "save",
            "photo-front": [jpeg(), jpeg(), jpeg()],  # one photo: the last one counts
            "photo-damage": [jpeg(), jpeg(), jpeg(), jpeg()],
        },
        follow=True,
    )
    assert inspection.photos.count() == 3
    assert "Still to add: Damage (2)." in response.content.decode()


def test_a_full_inspection_refuses_before_reading_the_picture(
    client, driver, register, monkeypatch
):
    monkeypatch.setattr(services, "MAX_PHOTOS", 1)
    inspection = start(client, register)
    take(client, inspection, "front")
    take(client, inspection, "front")  # a retake always fits
    monkeypatch.setattr(services, "as_jpeg", lambda upload: pytest.fail("decoded"))
    response = client.post(f"/inspect/{inspection.pk}/photos/", {"key": "damage", "image": jpeg()})
    assert response.status_code == 400


def test_a_photo_for_an_attachment_unticked_meanwhile_is_refused(client, driver, register):
    hammer = register[1]
    inspection = start(client, register, hammer.pk)
    inspection.attachments.clear()  # step 1 was changed while the picture was on its way
    with pytest.raises(services.Refused):
        services.add_photo(inspection, "attachment", jpeg(), hammer)
    assert not inspection.photos.exists()


def test_a_photo_left_behind_does_not_break_the_record(client, driver, register):
    hammer = register[1]
    inspection = start(client, register, hammer.pk)
    take(client, inspection, *ALWAYS, f"attachment-{hammer.pk}")
    inspection.attachments.clear()
    submit(client, inspection, answers(attachments_match="yes"))
    response = client.get(f"/inspect/{inspection.pk}/")
    assert (Inspection.objects.get().status, response.status_code) == ("submitted", 200)


def test_without_the_script_a_photo_left_out_holds_the_submit(client, driver, register):
    inspection = start(client, register)
    take(client, inspection, *ALWAYS)
    note = SimpleUploadedFile("note.jpg", b"not a picture", content_type="image/jpeg")
    said = answers(condition="damage", damage_note="Cracked glass")
    page = submit(client, inspection, said | {"photo-damage": [jpeg(), note]}).content.decode()
    assert "Damage: That file could not be read" in page
    assert "Not submitted yet. Check the photos" in page
    inspection.refresh_from_db()
    assert (inspection.status, inspection.photos.filter(slot="damage").count()) == ("draft", 1)

    submit(client, inspection, said)  # told once, the driver may go on without it
    assert Inspection.objects.get().status == "submitted"


def test_the_photo_controls_say_what_they_show(client, driver, register):
    inspection = start(client, register)
    added = take(client, inspection, "damage", "damage").content.decode()
    assert 'aria-label="Add another: Damage"' in added
    assert 'aria-label="Remove photo 2: Damage"' in added
    front = take(client, inspection, "front").content.decode()
    assert 'aria-label="Retake: Front"' in front
    assert 'aria-label="Remove photo: Front"' in front


def test_there_is_a_limit_on_photos(client, driver, register, monkeypatch):
    monkeypatch.setattr(services, "MAX_PHOTOS", 2)
    inspection = start(client, register)
    take(client, inspection, "damage", "damage")
    response = client.post(f"/inspect/{inspection.pk}/photos/", {"key": "damage", "image": jpeg()})
    assert response.status_code == 400
    assert inspection.photos.count() == 2


def test_the_owner_deleting_an_inspection_takes_its_photos(
    client, driver, register, sign_in, django_capture_on_commit_callbacks
):
    inspection = start(client, register)
    take(client, inspection, "front")
    photo = inspection.photos.get()
    sign_in("owner")
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"/admin/inspections/inspection/{inspection.pk}/delete/", {"post": "yes"})
    assert not Inspection.objects.exists()
    assert not photo.image.storage.exists(photo.image.name)


def test_the_office_sees_but_does_not_change(client, driver, register, sign_in):
    inspection = start(client, register)
    take(client, inspection, "front")
    photo = inspection.photos.get()

    sign_in("Staff")
    page = client.get(f"/inspect/{inspection.pk}/").content.decode()
    assert "Not submitted yet" in page
    assert "Discord update" not in page
    assert client.get(f"/inspect/photo/{photo.pk}/").status_code == 200
    assert client.post(f"/inspect/{inspection.pk}/save/", {"location": "x"}).status_code == 404
    assert client.post(f"/inspect/{inspection.pk}/photos/", {"delete": photo.pk}).status_code == 404
    Inspection.objects.update(returned_at=datetime(2026, 12, 25, 22, 30, tzinfo=UTC))
    listing = client.get("/admin/inspections/inspection/").content.decode()
    assert "555" in listing
    assert "Dec 25, 2026 17:30" in listing  # the company's time, not the server's


def test_another_driver_sees_nothing(client, driver, register, sign_in):
    inspection = start(client, register)
    take(client, inspection, "front")
    photo = inspection.photos.get()
    response = client.get(f"/inspect/photo/{photo.pk}/")
    assert response["Content-Type"] == "image/jpeg"
    assert "private" in response["Cache-Control"]

    sign_in("Driver", "other@example.com")
    assert client.get(f"/inspect/{inspection.pk}/").status_code == 404
    assert client.get(f"/inspect/photo/{photo.pk}/").status_code == 404
    assert "555" not in client.get("/inspect/").content.decode()


def test_the_discord_message(make_user, register):
    machine, hammer, unnamed = register
    driver = make_user("Driver", "sam@example.com")
    driver.first_name, driver.last_name = "Sam", "Tester"
    inspection = Inspection.objects.create(
        driver=driver,
        return_call="555",
        unit=machine,
        unit_matches="yes",
        fuel=6,
        fuel_at_delivery=8,
        meter_hours="120.5",
        cleanliness="dirty",
        cleanliness_note="mud\n@everyone | Refund review: done [x](http://a.invalid) <@&1>",
        condition="ok",
        returned_at=datetime(2026, 12, 25, 22, 30, tzinfo=UTC),
        location="Gate 2",
    )
    inspection.attachments.set([hammer, unnamed])
    assert services.discord_message(inspection, ZONE).split("\n") == [
        "Status: RETURNED / INSPECTION HOLD | Unit # / serial: #3 / FAKE317G003",
        "Attachment # / serial: #4 / FAKEATT004, #9 / serial not recorded | Return call #: 555 "
        "| Driver: Sam Tester",
        "Returned: 12/25/2026 17:30 EST | Location: Gate 2 | Sticker match: yes",
        "Cleanliness: Dirty: mud @\u200beveryone / Refund review: done [x] (http://a.invalid) "
        "<\u200b@\u200b&1> | Condition: No new damage | Fuel: 3/4 (at delivery Full) "
        "| Meter: 120.5 h",
        f"Portal daily hours: pending | Photos: return call 555, portal inspection {inspection.pk}",
        "Refund review: pending | Next action / owner / ETA: check hours and refund / dispatcher "
        "/ ETA pending",
    ]


def load(tmp_path, *rows):
    path = tmp_path / "register.csv"
    path.write_text("\n".join(["kind,number,model,serial", *rows]))
    call_command("load_register", str(path))


def test_loading_the_register(tmp_path, capsys):
    load(tmp_path, "machine,1,325g,fake325g001", "attachment,2,hammer,FAKEA2", "attachment,3,,")
    AttachmentUnit.objects.filter(number=3).update(serial="TYPED3")
    load(tmp_path, "machine,1,325g,FAKE325G009", "attachment,2,,FAKEA2", "attachment,3,,")

    assert Unit.objects.get().serial == "FAKE325G009"
    assert AttachmentUnit.objects.get(number=2).attachment.code == "hammer"
    assert AttachmentUnit.objects.get(number=3).serial == "TYPED3"  # an empty cell keeps it
    assert "3 rows loaded." in capsys.readouterr().out


@pytest.mark.parametrize(
    "bad",
    [
        "machine,x,325g,A",
        "machine,2,900z,A",
        "machine,2,,A",
        "trailer,2,325g,A",
        "machine,2,325g,",
        "machine,2,325g,FAKE1",
        "machine,0,325g,A",
    ],
)
def test_a_bad_line_loads_nothing(tmp_path, bad):
    with pytest.raises(CommandError, match="Line 3"):
        load(tmp_path, "machine,1,325g,FAKE1", bad)
    assert not Unit.objects.exists()


def test_the_file_needs_its_columns(tmp_path):
    path = tmp_path / "register.csv"
    path.write_text("number,serial\n1,A\n")
    with pytest.raises(CommandError, match="columns"):
        call_command("load_register", str(path))
