"""A18 to A21: the Towbook CSV and Excel import (backend.md section 6). Made-up data only."""

import io
import struct
import zipfile
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.core.models import ActivityEvent
from apps.imports import read
from apps.imports.models import ImportBatch

FIXTURES = Path(__file__).parent / "fixtures" / "imports"
FORMATS = ("calls.xlsx", "calls.xls", "calls_cp1252.csv")
UPLOAD = "/admin/imports/importbatch/add/"
HEADINGS = [
    "Call #", "Date", "Reason", "Bill To", "Contact Name", "Phone", "Alternate Phone", "Email",
    "Company", "Driver License #", "Plate", "VIN", "DOB", "Notes",
]  # fmt: skip


def fixture(name):
    return (FIXTURES / name).read_bytes()


def page(batch):
    return f"/admin/imports/importbatch/{batch.pk}/change/"


@pytest.fixture
def manager(sign_in):
    return sign_in("Manager")


@pytest.fixture
def upload(client, manager, run_jobs):
    """Upload through the screen and let the worker read it. Returns the import."""

    def send(name, data=None, *, work=True, **post):
        file = SimpleUploadedFile(name, fixture(name) if data is None else data)
        response = client.post(UPLOAD, {"file": file, "source": "towbook", **post}, follow=True)
        assert response.status_code == 200
        batch = ImportBatch.objects.order_by("-pk").first()
        if work:
            run_jobs()
            batch.refresh_from_db()
        return batch

    return send


def refused(client, name, data):
    """The message of an upload that is turned away on the form."""
    file = SimpleUploadedFile(name, data)
    response = client.post(UPLOAD, {"file": file, "source": "towbook"})
    assert response.status_code == 200
    assert not ImportBatch.objects.exists()
    return " ".join(response.context["form"].errors["file"])


def csv_bytes(rows, delimiter=","):
    return "".join(delimiter.join(row) + "\r\n" for row in rows).encode()


# A18: upload and read


@pytest.mark.parametrize("name", FORMATS)
def test_each_format_is_uploaded_and_read(upload, client, name):
    batch = upload(name)
    assert batch.status == "uploaded"
    assert batch.error == ""
    assert batch.mapping_used == {"sheet": 0, "header_row": 4}  # below the two titles
    assert batch.counts == {"rows": 13}  # the empty row is not one
    assert batch.file.name.startswith("imports/")
    assert "calls" not in batch.file.name  # not the uploader's name
    assert ActivityEvent.objects.get(verb="import.uploaded").object_id == str(batch.pk)

    rows = read.read(batch.read_file(), batch.file.name)
    assert read.headings(rows[3]) == HEADINGS
    dana = dict(zip(HEADINGS, rows[6], strict=True))
    assert dana["Phone"] == "9045550112"  # typed into Excel as a number
    assert dana["Call #"] == "1003"
    assert dana["Date"] == "2026-01-24"
    assert rows[15] == [""] * 14  # the empty row keeps its place
    assert rows[16][HEADINGS.index("Contact Name")] == "José Peña"
    assert rows[16][HEADINGS.index("Notes")] == "Wants the 35P’s bucket"

    response = client.get(page(batch))
    assert b"13 rows below the headings in row 4" in response.content


def test_the_cp1252_fixture_is_not_utf8():
    with pytest.raises(UnicodeDecodeError):
        fixture("calls_cp1252.csv").decode("utf-8")


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_csv_delimiters_are_found(delimiter):
    rows = [["Name", "Phone", "Email"], *[[f"Ann {n}", "9045550100", "a@example.com"]
                                          for n in range(5)]]  # fmt: skip
    assert read.read(csv_bytes(rows, delimiter), "a.csv") == rows


def test_a_utf8_file_with_a_byte_order_mark():
    data = "\ufeffName,Phone,Email\r\nJosé,9045550100,\r\n".encode()
    assert read.read(data, "a.csv")[1][0] == "José"
    assert read.read(data, "a.csv")[0][0] == "Name"


def test_the_header_row_guess():
    titles = [["Report"], ["From", "2026"], []]
    assert read.guess_header([*titles, ["Name", "Phone", "Email"]]) == 3
    assert read.guess_header([["Name", "Phone"], ["Ann", "9045550100"]]) == 0  # no better row
    assert read.guess_header([["x"]] * 20 + [["a", "b", "c"]]) == 0  # only 20 rows are searched


def test_blank_and_repeated_headings_get_names():
    assert read.headings(["Phone", "", "phone", "Phone"]) == [
        "Phone",
        "Column B",
        "phone (2)",
        "Phone (3)",
    ]


def test_the_same_headings_in_another_order_have_one_signature():
    assert read.signature(["Phone", "Name"]) == read.signature(["name", "PHONE"])
    assert read.signature(["Phone", "Name"]) != read.signature(["Phone", "Email"])


def test_only_spreadsheets_are_taken(client, manager):
    assert "Choose a .csv, .xlsx or .xls" in refused(client, "list.pdf", b"%PDF-1.4")


def test_a_file_over_10_mb_is_refused(client, manager):
    assert "over 10 MB" in refused(client, "big.csv", b"a" * (read.MAX_BYTES + 1))
    read.check_size(b"a" * read.MAX_BYTES)


def packed(size, *, declared=None):
    """A small zip that unpacks to `size` bytes, saying it unpacks to `declared`."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        with archive.open("xl/worksheets/sheet1.xml", "w") as member:
            for start in range(0, size, 1 << 20):
                member.write(bytes(min(1 << 20, size - start)))
    data = buffer.getvalue()
    if declared is not None:
        data = data.replace(struct.pack("<I", size), struct.pack("<I", declared))
    return data


@pytest.mark.parametrize("declared", [None, 1000])
def test_an_xlsx_that_unpacks_past_100_mb_is_refused(client, manager, declared):
    data = packed(read.MAX_UNZIPPED + 1, declared=declared)
    assert len(data) < read.MAX_BYTES
    assert "more than 100 MB" in refused(client, "bomb.xlsx", data)


def test_an_xlsx_under_the_unpacked_limit_passes_the_check():
    read.check_size(packed(5 * 1024 * 1024))


def calls(number):
    return [["Name", "Phone", "Email"], *[["Ann", "9045550100", ""]] * number]


def test_more_than_50000_rows_are_refused_by_the_worker(upload, client):
    batch = upload("long.csv", csv_bytes([["Title"], *calls(read.MAX_ROWS + 1)]))
    assert batch.status == "failed"
    assert batch.error == "The file has more than 50,000 rows."
    assert b"more than 50,000 rows" in client.get(page(batch)).content


def test_50000_rows_below_the_headings_are_taken(upload):
    batch = upload("long.csv", csv_bytes([["Title"], *calls(read.MAX_ROWS)]))
    assert (batch.status, batch.counts) == ("uploaded", {"rows": 50_000})


def test_too_many_columns_are_refused():
    with pytest.raises(read.Unreadable, match="more than 200 columns"):
        read.read(csv_bytes([["a"] * 201]), "wide.csv")


@pytest.mark.parametrize(
    ("name", "data", "why"),
    [
        ("broken.xlsx", b"not a workbook at all", "could not be read as a spreadsheet"),
        ("broken.xls", bytes.fromhex("d0cf11e0a1b11ae1") + b"\x01" * 600, "could not be read"),
        ("utf16.csv", "Name,Phone".encode("utf-16"), "not a UTF-8 or Windows text file"),
        ("empty.csv", b"\r\n\r\n", "The file is empty."),
    ],
)
def test_a_file_that_cannot_be_read_says_why(upload, name, data, why):
    batch = upload(name, data)
    assert batch.status == "failed"
    assert why in batch.error


def test_a_file_seen_before_is_warned_about(client, upload):
    upload("calls.xlsx", work=False)
    file = SimpleUploadedFile("again.xlsx", fixture("calls.xlsx"))
    response = client.post(UPLOAD, {"file": file, "source": "upload"}, follow=True)
    assert "This same file was uploaded before" in response.content.decode()
    assert ImportBatch.objects.count() == 2  # warned, not refused


def test_staff_cannot_upload(client, sign_in):
    sign_in("Staff")
    file = SimpleUploadedFile("calls.xlsx", fixture("calls.xlsx"))
    assert client.post(UPLOAD, {"file": file, "source": "towbook"}).status_code == 403
    assert not ImportBatch.objects.exists()


def test_a_file_that_keeps_stopping_the_worker_is_given_up(upload, run_jobs):
    batch = upload("calls.xlsx", work=False)
    ProcrastinateJob.objects.filter(task_name="imports.read_upload").update(attempts=3)
    run_jobs()
    batch.refresh_from_db()
    assert batch.status == "failed"
    assert "stopped several times" in batch.error
