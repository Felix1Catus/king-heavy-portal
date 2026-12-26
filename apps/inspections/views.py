"""The driver's pages, made for a phone. A driver sees only their own inspections."""

from collections import Counter
from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, permission_required
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from apps.core import activity

from . import services
from .forms import CHECK_FIELDS, DraftForm, MachineForm, SubmitForm
from .models import Inspection, Photo, driver_name

Slot = Photo.Slot

# In the session: what was posted when a submit was turned down, to show it once with its errors.
TRIED = "inspection_tried"
# Without the script every picked file comes in one request: only so many are read.
PER_POST = 12


def for_drivers(view):
    """For whoever may fill in an inspection. Times are the business's, and nothing is cached."""

    @never_cache
    @login_required
    @permission_required("inspections.add_inspection", raise_exception=True)
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        with timezone.override(services.business_zone()):
            return view(request, *args, **kwargs)

    return wrapped


def as_id(value):
    """A database id sent with a request, or None."""
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 18 else None


def may_view(user, inspection):
    return inspection.driver_id == user.pk or user.has_perm("inspections.view_inspection")


def visible(request, pk):
    """The inspection, or 404 so that a driver learns nothing of anyone else's."""
    inspection = get_object_or_404(
        Inspection.objects.select_related("driver", "unit__equipment"), pk=pk
    )
    if not may_view(request.user, inspection):
        raise Http404
    return inspection


def own_draft(request, pk):
    """Only whoever started an inspection adds to it, and only until it is submitted."""
    inspection = visible(request, pk)
    if inspection.driver_id != request.user.pk or inspection.submitted:
        raise Http404
    return inspection


def save_fields(inspection, data):
    """Keep what was typed on step 2, leaving out any value that cannot be read.

    Only the fields that were sent are written: a page showing older answers cannot put them back.
    Returns what could not be kept, or None when the inspection is already submitted.
    """
    with transaction.atomic():
        row = Inspection.objects.select_for_update().get(pk=inspection.pk)
        if row.submitted:
            return None
        form = DraftForm(data, instance=row)
        form.is_valid()  # puts every readable value on the row
        sent = [name for name in form.fields if name in data]
        row.save(update_fields=[name for name in sent if name not in form.errors])
    return [
        f"{form[name].label}: {' '.join(form.errors[name])}" for name in sent if name in form.errors
    ]


# Photo slots are named "front", "damage" and so on, and "attachment-<id>" for an attachment's own.


def parse_key(inspection, key):
    slot, _, unit_id = key.partition("-")
    if slot not in Slot.values or (slot == Slot.ATTACHMENT) != bool(unit_id):
        raise services.Refused("Unknown photo.")
    if not unit_id:
        return slot, None
    unit = inspection.attachments.filter(pk=as_id(unit_id)).first() if as_id(unit_id) else None
    if unit is None:
        raise services.Refused("That attachment is not on this inspection.")
    return slot, unit


def _slot_name(slot, unit):
    return f"Attachment #{unit.number}" if unit else str(Slot(slot).label)


def slot_box(inspection, slot, unit=None):
    """What one photo slot shows."""
    photos = [
        photo
        for photo in inspection.photos.all()
        if photo.slot == slot and photo.attachment_unit_id == (unit.pk if unit else None)
    ]
    single = slot in services.SINGLE
    return {
        "key": f"{slot}-{unit.pk}" if unit else slot,
        "label": _slot_name(slot, unit),
        "photos": photos,
        "single": single,
        # The button's words, which its accessible name starts with too.
        "action": "Add photo" if not photos else "Retake" if single else "Add another",
    }


@for_drivers
@require_safe
def home(request):
    mine = Inspection.objects.filter(driver=request.user).select_related("unit__equipment")
    return render(
        request,
        "inspections/home.html",
        {
            "drafts": mine.filter(status=Inspection.Status.DRAFT),
            "recent": mine.filter(status=Inspection.Status.SUBMITTED)[:10],
        },
    )


def _warn_if_done(request, inspection):
    done = Inspection.objects.filter(
        return_call=inspection.return_call, status=Inspection.Status.SUBMITTED
    )
    if done.exists():
        messages.warning(
            request,
            f"An inspection for return call {inspection.return_call} was already submitted. "
            "Carry on only if this is another machine or a correction, and say so in the notes.",
        )


def _same_choices(draft, data):
    return (
        data["contract"] == draft.contract
        and data["attachments_other"] == draft.attachments_other
        and data["attachments_missing"] == draft.attachments_missing
        and set(data["attachments"]) == set(draft.attachments.all())
    )


@for_drivers
def new(request):
    form = MachineForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        with transaction.atomic():
            # One at a time for each driver, so that two quick taps make one inspection.
            get_user_model().objects.select_for_update(no_key=True).get(pk=request.user.pk)
            started = Inspection.objects.filter(
                driver=request.user,
                status=Inspection.Status.DRAFT,
                return_call=data["return_call"],
                unit=data["unit"],
                unit_other=data["unit_other"],
            ).first()
            if not started:
                form.instance.driver = request.user
                inspection = form.save()
        if not started:
            _warn_if_done(request, inspection)
            return redirect("inspections:detail", inspection.pk)
        if _same_choices(started, data):
            messages.info(request, "You had already started this one. Carry on here.")
            return redirect("inspections:detail", started.pk)
        messages.warning(
            request,
            "You had already started this one, and what you just chose was not saved. "
            "Change it here.",
        )
        return redirect("inspections:machine", started.pk)
    return render(request, "inspections/machine.html", {"form": form})


STEP_ONE = [name for name in MachineForm._meta.fields if name != "attachments"]


@for_drivers
def machine(request, pk):
    """Step 1 again, for a wrong choice."""
    own_draft(request, pk)
    with transaction.atomic():
        # Under the row's lock: a submit that is in flight must not be written over.
        inspection = Inspection.objects.select_for_update().get(pk=pk)
        if inspection.submitted:
            raise Http404
        before_unit = (inspection.unit_id, inspection.unit_other)
        before = set(inspection.attachments.all())
        form = MachineForm(request.POST or None, instance=inspection)
        if request.method == "POST" and form.is_valid():
            inspection = form.save(commit=False)
            after = set(form.cleaned_data["attachments"])
            # The answers were about what was chosen before.
            if (inspection.unit_id, inspection.unit_other) != before_unit:
                inspection.unit_matches = inspection.serial_seen = ""
            if after != before:
                inspection.attachments_match = ""
            changed = [*STEP_ONE, "unit_matches", "serial_seen", "attachments_match"]
            inspection.save(update_fields=changed)
            form.save_m2m()
            for gone in inspection.photos.filter(attachment_unit__in=before - after):
                services.remove_photo(inspection, gone.pk)
            return redirect("inspections:detail", inspection.pk)
    return render(request, "inspections/machine.html", {"form": form, "inspection": inspection})


def _summary(request, inspection):
    context = {"inspection": inspection, "own": inspection.driver_id == request.user.pk}
    if inspection.submitted:
        facts = inspection.facts
        numbers = {unit["id"]: unit["number"] for unit in facts["attachments"]}
        context["facts"] = facts
        context["urgent"] = services.escalations(inspection)
        context["concerns"] = services.concerns(inspection)
        context["message"] = services.discord_message(inspection, services.business_zone())
        context["channel"] = services.channel(inspection)
        context["photos"] = [
            (photo, f"{photo} #{numbers[photo.attachment_unit_id]}")
            if photo.attachment_unit_id in numbers
            else (photo, str(photo))
            for photo in inspection.photos.all()
        ]
    else:
        context["facts"] = {"driver": driver_name(inspection.driver)}
    return render(request, "inspections/done.html", context)


def _check_page(request, inspection, form):
    units = list(inspection.attachments.all())
    context = {
        "inspection": inspection,
        "form": form,
        "slots": {slot: slot_box(inspection, slot) for slot in Slot.values},
        "attachment_slots": [slot_box(inspection, Slot.ATTACHMENT, unit) for unit in units],
        "attachments": units,
    }
    return render(request, "inspections/check.html", context)


def _files_in_the_form(request, inspection):
    """Photos posted with the form itself, where the script did not send them one by one.

    False when any of them was not taken, and the driver has been told which.
    """
    picked = []
    all_taken = True
    for name in request.FILES:
        uploads = request.FILES.getlist(name)
        try:
            slot, unit = parse_key(inspection, name.removeprefix("photo-"))
        except services.Refused as error:
            messages.error(request, str(error))
            all_taken = False
            continue
        if slot in services.SINGLE:
            uploads = uploads[-1:]
        picked += [(slot, unit, upload) for upload in uploads]
    if left := picked[PER_POST:]:
        counts = Counter(_slot_name(slot, unit) for slot, unit, _ in left)
        still = ", ".join(f"{name} ({count})" for name, count in counts.items())
        messages.error(
            request, f"Only {PER_POST} photos are taken at a time. Still to add: {still}."
        )
        all_taken = False
    for slot, unit, upload in picked[:PER_POST]:
        try:
            services.add_photo(inspection, slot, upload, unit)
        except services.Refused as error:
            messages.error(request, f"{_slot_name(slot, unit)}: {error}")
            all_taken = False
    return all_taken


@transaction.atomic
def _submit(request, inspection):
    """Check and submit under the row's lock. False when something is missing."""
    row = Inspection.objects.select_for_update().get(pk=inspection.pk)
    if row.submitted:
        return True
    form = SubmitForm(request.POST, instance=row)
    if not form.is_valid():
        return False
    row.status = Inspection.Status.SUBMITTED
    row.submitted_at = timezone.now()
    row.record = row.snapshot()
    row.save()
    activity.log("inspection.submitted", request=request, obj=row, return_call=row.return_call)
    return True


def _form_to_show(request, inspection):
    tried = request.session.pop(TRIED, None)
    if tried and tried["pk"] == inspection.pk:
        form = SubmitForm(tried["data"], instance=inspection)
        form.is_valid()
        return form
    initial = {} if inspection.returned_at else {"returned_at": timezone.localtime()}
    return DraftForm(instance=inspection, initial=initial)


@for_drivers
def detail(request, pk):
    inspection = visible(request, pk)
    if inspection.submitted or inspection.driver_id != request.user.pk:
        return _summary(request, inspection)
    if request.method != "POST":
        return _check_page(request, inspection, _form_to_show(request, inspection))

    here = redirect("inspections:detail", inspection.pk)
    all_taken = _files_in_the_form(request, inspection)
    rejected = save_fields(inspection, request.POST)
    if photo_id := as_id(request.POST.get("delete_photo", "")):
        services.remove_photo(inspection, photo_id)
        return here
    if request.POST.get("action") != "submit":
        for problem in rejected or []:
            messages.error(request, f"Not saved. {problem}")
        messages.success(request, "Saved. Finish it when you are ready.")
        return here
    # A submitted inspection is locked, so never with a photo the driver picked left out unseen.
    if not all_taken:
        messages.error(request, "Not submitted yet. Check the photos, then submit again.")
        return here
    if not _submit(request, inspection):
        data = {name: request.POST.get(name, "") for name in CHECK_FIELDS}
        request.session[TRIED] = {"pk": inspection.pk, "data": data}
    return here


@for_drivers
@require_POST
def save(request, pk):
    """The script saves what is typed, so that a phone closing the page loses nothing."""
    inspection = own_draft(request, pk)
    rejected = save_fields(inspection, request.POST)
    if rejected is None:
        return HttpResponse(status=409)
    if rejected:
        return HttpResponse(" ".join(rejected), content_type="text/plain; charset=utf-8")
    return HttpResponse(status=204)


@for_drivers
@require_POST
def photos(request, pk):
    """One photo added or removed. Answers with the slot as it now looks."""
    inspection = own_draft(request, pk)
    try:
        slot, unit = parse_key(inspection, request.POST.get("key", ""))
        if "delete" in request.POST:
            # One already gone, to a retake or a second tap, is not an error.
            if photo_id := as_id(request.POST["delete"]):
                services.remove_photo(inspection, photo_id)
        else:
            if not (upload := request.FILES.get("image")):
                raise services.Refused("No photo arrived. Try again.")
            services.add_photo(inspection, slot, upload, unit)
    except services.Refused as error:
        return HttpResponse(str(error), status=400, content_type="text/plain; charset=utf-8")
    return render(request, "inspections/_slot.html", {"slot": slot_box(inspection, slot, unit)})


@login_required
@require_safe
def photo(request, photo_id):
    """Uploads have no public address: each photo is served to those who may see it."""
    photo = get_object_or_404(Photo.objects.select_related("inspection"), pk=photo_id)
    if not may_view(request.user, photo.inspection):
        raise Http404
    try:
        image = (photo.thumbnail if "small" in request.GET else photo.image).open("rb")
    except FileNotFoundError as error:
        raise Http404 from error
    response = FileResponse(image, content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=3600"
    return response
