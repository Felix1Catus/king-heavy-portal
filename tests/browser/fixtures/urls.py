"""The real URLs plus the fixture page, which only the browser tests serve."""

from pathlib import Path

from django.http import HttpResponse
from django.template import Context, Template
from django.urls import path

from config.urls import urlpatterns as real

HERE = Path(__file__).resolve().parent


def step(number, x, y, text, *buttons):
    return {
        "id": f"s{number}",
        "type": "step",
        "position": {"x": x, "y": y},
        "data": {"title": f"Step {number}", "text": text, "buttons": list(buttons)},
    }


GRAPH = {
    "nodes": [
        step(
            1,
            40,
            20,
            "What would you like to rent?",
            {"id": "b5", "label": "317G", "target": "s2"},
            {"id": "b6", "label": "35P", "target": None},
        ),
        step(2, 40, 340, "Do you need an operator?", {"id": "b7", "label": "Yes", "target": None}),
        step(3, 440, 340, "Thank you."),
    ],
    # The same edge options the flow editor prototype draws with.
    "edges": [
        {
            "id": "s1-b5",
            "source": "s1",
            "sourceHandle": "b5",
            "target": "s2",
            "targetHandle": "in",
            "type": "smoothstep",
            "pathOptions": {"offset": 18, "borderRadius": 8},
            "markerEnd": {"type": "arrowclosed", "color": "#5b6478"},
            "updatable": "target",
        }
    ],
}


def fixture_page(request):
    template = Template((HERE / "csp_fixture.html").read_text())
    return HttpResponse(template.render(Context({"graph": GRAPH})))


urlpatterns = [path("csp-fixture/", fixture_page), *real]
