"""The driver's pages, made for a phone. A driver sees only their own inspections."""

from functools import wraps

from django.contrib import messages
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
from .models import Inspection, Photo

Slot = Photo.Slot

# In the session: what was posted when a submit was turned down, to show it once with its errors.
TRIED = "inspection_tried"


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
    """Keep what was typed on step 2, leaving out any value that cannot be read."""
    with transaction.atomic():
        row = Inspection.objects.select_for_update().get(pk=inspection.pk)
        if row.submitted:
            return False
        form = DraftForm(data, instance=row)
        form.is_valid()  # puts every readable value on the row
        row.save(update_fields=[name for name in form.fields if name not in form.errors])
    return True


# Photo slots are named "front", "damage" and so on, and "attachment-<id>" for an attachment's own.


def parse_key(inspection, key):
    slot, _, unit_id = key.partition("-")
    if slot not in Slot.values or (slot == Slot.ATTACHMENT) != bool(unit_id):
        raise services.Refused("Unknown photo.")
    if not unit_id:
        return slot, None
    unit = inspection.attachments.filter(pk=unit_id).first() if unit_id.isdigit() else None
    if unit is None:
        raise services.Refused("That attachment is not on this inspection.")
    return slot, unit


def slot_box(inspection, slot, unit=None, label=None):
    """What one photo slot shows."""
    photos = [
        photo
        for photo in inspection.photos.all()
        if photo.slot == slot and photo.attachment_unit_id == (unit.pk if unit else None)
    ]
    return {
        "key": f"{slot}-{unit.pk}" if unit else slot,
        "label": label or (f"Attachment #{unit.number}" if unit else Slot(slot).label),
        "photos": photos,
        "single": slot in services.SINGLE,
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


@for_drivers
def new(request):
    form = MachineForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        # A second tap, or coming back to it: go on with the one already started.
        started = Inspection.objects.filter(
            driver=request.user,
            status=Inspection.Status.DRAFT,
            return_call=data["return_call"],
            unit=data["unit"],
            unit_other=data["unit_other"],
        ).first()
        if started:
            messages.info(request, "You had already started this one. Carry on here.")
            return redirect("inspections:detail", started.pk)
        form.instance.driver = request.user
        inspection = form.save()
        _warn_if_done(request, inspection)
        return redirect("inspections:detail", inspection.pk)
    return render(request, "inspections/machine.html", {"form": form})


@for_drivers
def machine(request, pk):
    """Step 1 again, for a wrong choice."""
    inspection = own_draft(request, pk)
    before_unit = (inspection.unit_id, inspection.unit_other)
    before = set(inspection.attachments.all())
    form = MachineForm(request.POST or None, instance=inspection)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            inspection = form.save()
            after = set(inspection.attachments.all())
            # The answers were about what was chosen before.
            if (inspection.unit_id, inspection.unit_other) != before_unit:
                inspection.unit_matches = ""
            if after != before:
                inspection.attachments_match = ""
            inspection.save(update_fields=["unit_matches", "attachments_match"])
            for gone in inspection.photos.filter(attachment_unit__in=before - after):
                services.remove_photo(inspection, gone.pk)
        return redirect("inspections:detail", inspection.pk)
    return render(request, "inspections/machine.html", {"form": form, "inspection": inspection})


def _summary(request, inspection):
    zone = services.business_zone()
    context = {"inspection": inspection, "own": inspection.driver_id == request.user.pk}
    context["driver"] = services.driver_name(inspection.driver)
    if inspection.submitted:
        context["concerns"] = services.concerns(inspection)
        context["message"] = services.discord_message(inspection, zone)
        context["channel"] = services.channel(inspection)
        context["photos"] = inspection.photos.select_related("attachment_unit")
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
    """Photos posted with the form itself, where the script did not send them one by one."""
    for name in request.FILES:
        for upload in request.FILES.getlist(name):
            try:
                slot, unit = parse_key(inspection, name.removeprefix("photo-"))
                services.add_photo(inspection, slot, upload, unit)
            except services.Refused as error:
                messages.error(request, str(error))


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
    _files_in_the_form(request, inspection)
    save_fields(inspection, request.POST)
    if (photo_id := request.POST.get("delete_photo", "")).isdigit():
        services.remove_photo(inspection, photo_id)
        return here
    if request.POST.get("action") != "submit":
        messages.success(request, "Saved. Finish it when you are ready.")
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
    return HttpResponse(status=204 if save_fields(inspection, request.POST) else 409)


@for_drivers
@require_POST
def photos(request, pk):
    """One photo added or removed. Answers with the slot as it now looks."""
    inspection = own_draft(request, pk)
    try:
        if (photo_id := request.POST.get("delete", "")).isdigit():
            photo = get_object_or_404(inspection.photos, pk=photo_id)
            slot, unit = photo.slot, photo.attachment_unit
            services.remove_photo(inspection, photo.pk)
        else:
            slot, unit = parse_key(inspection, request.POST.get("key", ""))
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
        image = photo.image.open("rb")
    except FileNotFoundError as error:
        raise Http404 from error
    response = FileResponse(image, content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=3600"
    return response
