"""B4: flows, the seeded version 1, and versions that never change."""

import pytest
from django.db import IntegrityError, transaction

from apps.flows.models import CHAT, Flow, FlowVersion, Immutable
from chatengine.graph import default_flow, load_graph

pytestmark = pytest.mark.django_db


def test_version_1_of_the_default_flow_is_published():
    flow = Flow.objects.get(key=CHAT)
    version = flow.published
    assert (version.number, version.flow, FlowVersion.objects.count()) == (1, flow, 1)
    assert version.graph == flow.draft == default_flow()
    assert load_graph(version.graph).start == "s1"


def test_the_model_refuses_to_change_or_delete_a_version():
    version = FlowVersion.objects.get()
    version.note = "Changed"
    with pytest.raises(Immutable):
        version.save()
    with pytest.raises(Immutable):
        version.delete()


def test_the_database_refuses_it_too():
    for change in (
        lambda: FlowVersion.objects.update(note="Changed"),
        lambda: FlowVersion.objects.all()._raw_delete("default"),
    ):
        with pytest.raises(IntegrityError, match="stays as it is"), transaction.atomic():
            change()
    assert FlowVersion.objects.get().note == "Starting flow"


def test_a_new_version_can_be_published():
    flow = Flow.objects.get(key=CHAT)
    flow.published = FlowVersion.objects.create(flow=flow, number=2, graph=flow.draft)
    flow.save()
    assert Flow.objects.get(key=CHAT).published.number == 2
