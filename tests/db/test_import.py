"""A18 to A21: the Towbook CSV and Excel import (backend.md section 6). Made-up data only."""

import csv
import io
import struct
import subprocess
import threading
import time
import zipfile
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.consent import services as consent
from apps.consent.models import ConsentEvent, ConsentState, Suppression
from apps.contacts.models import Contact, ContactMethod
from apps.contacts.services import add_method, do_not_contact, merge
from apps.core import jobs
from apps.core.models import ActivityEvent
from apps.imports import commit as commit_job
from apps.imports import mapping, match, read, services, tasks
from apps.imports import parse as parsing
from apps.imports.models import ImportBatch, ImportMapping, ImportRow
from apps.imports.parse import parse
from apps.imports.preview import judge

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
    assert b"13 rows below the headings." in response.content


def test_the_cp1252_fixture_is_not_utf8():
    with pytest.raises(UnicodeDecodeError):
        fixture("calls_cp1252.csv").decode("utf-8")


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_csv_delimiters_are_found(delimiter):
    """Also with commas in a title line and in names, which csv.Sniffer took for the separator."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter)
    titles = [["King Heavy, Jacksonville, FL"], ["From 1 May, to 2 May"], []]
    people = [["Name", "Phone", "Email", "Notes"]]
    people += [[f"Lee, Ann {n}", "9045550100", "a@example.com", "a; b; c; d; e"] for n in range(5)]
    writer.writerows(titles + people)
    rows = read.read(buffer.getvalue().encode(), "a.csv")
    assert rows[3:] == people
    assert read.guess_header(rows) == 3


def test_a_csv_of_one_or_two_columns():
    assert read.read(b"Phone\r\n9045550100\r\n", "a.csv") == [["Phone"], ["9045550100"]]
    assert read.read(b"Name;Phone\r\nLee, Ann;9045550100\r\n", "a.csv")[1] == [
        "Lee, Ann",
        "9045550100",
    ]


def test_a_utf8_file_with_a_byte_order_mark():
    data = "\ufeffName,Phone,Email\r\nJosé,9045550100,\r\n".encode()
    assert read.read(data, "a.csv")[1][0] == "José"
    assert read.read(data, "a.csv")[0][0] == "Name"


WORDY_TITLE = ["Call Report", "From January", "To February"]


def test_the_header_row_guess():
    titles = [["Report"], ["From", "2026"], []]
    assert read.guess_header([*titles, ["Name", "Phone", "Email"]]) == 3
    assert read.guess_header([["Name", "Phone"], ["Ann", "9045550100"]]) == 0  # no better row
    assert read.guess_header([["x"]] * 20 + [["a", "b", "c"]]) == 0  # only 20 rows are searched
    # Two column names we know beat an earlier line of words.
    named = ["Name", "Phone", "Driver License #", "DOB"]
    person = ["Ann Lee", "904-555-0100", "B1001-555-00", "1980-02-03"]
    assert read.guess_header([WORDY_TITLE, named, person]) == 1
    assert (
        read.guess_header([["Caller", "Tel", "Town"], ["Kevin Ray", "904-555-0100", "Irvine"]]) == 0
    )


def test_a_wordy_title_line_does_not_unlock_the_private_columns(upload, client):
    named = ["Name", "Phone", "Driver License #", "DOB"]
    person = ["Ann Lee", "904-555-0100", "B1001-555-00", "1980-02-03"]
    batch = upload("titled.csv", csv_bytes([WORDY_TITLE, named, person]))
    assert batch.mapping_used == {"sheet": 0, "header_row": 2}
    form = mapping_form(client, batch)
    assert form.fields["column_2"].disabled
    assert form.fields["column_3"].disabled
    html = client.get(page(batch)).content.decode()
    assert "B1001-555-00" not in html
    assert "1980-02-03" not in html


NAMED = ["Name", "Phone", "Driver License #", "DOB"]
PERSON = ["Ann Lee", "904-555-0100", "B1001-555-00", "1980-02-03"]
SECRETS = ("B1001-555-00", "1980-02-03")


def disabled(form):
    return [form.fields[f"column_{i}"].disabled for i in range(len(form.sheet.names))]


def shows_no_secret(client, batch):
    html = client.get(page(batch)).content.decode()
    return not any(secret in html for secret in SECRETS)


@pytest.mark.parametrize(
    "above",
    [
        ["Customer", "", "Contact", ""],
        ["Customer", "", "Driver License", ""],
        ["Moving & Recovery", "Serving Jacksonville"],  # "vin" inside a word
        ["Payment Card Report", "Plate Summary"],
    ],
)
def test_a_line_above_the_headings_is_not_taken_for_them(upload, client, submit, above):
    batch = upload("a.csv", csv_bytes([above, NAMED, PERSON]))
    assert batch.mapping_used == {"sheet": 0, "header_row": 2}
    assert disabled(mapping_form(client, batch)) == [False, False, True, True]
    assert shows_no_secret(client, batch)
    submit(batch, rule="all")
    row = batch.rows.get()
    assert row.raw == {"Name": "Ann Lee", "Phone": "904-555-0100"}


def test_a_heading_written_over_two_lines_locks_its_columns(upload, client, submit):
    above = ["", "", "Driver License", "Date of Birth"]
    batch = upload("a.csv", csv_bytes([above, ["Name", "Phone", "Number", "Date"], PERSON]))
    assert batch.mapping_used["header_row"] == 2
    form = mapping_form(client, batch)
    assert disabled(form) == [False, False, True, True]
    assert [key for key, _ in form.fields["rule_column"].choices] == ["", "name", "phone"]
    assert shows_no_secret(client, batch)
    submit(batch, rule="all", change={"Number": "note", "Date": "note"})  # posted anyway
    assert batch.rows.get().raw == {"Name": "Ann Lee", "Phone": "904-555-0100"}


@pytest.mark.parametrize("row", [1, 3])  # a line above the headings, a person below them
def test_choosing_the_wrong_heading_row_does_not_unlock_the_columns(upload, client, run_jobs, row):
    rows = [["Customer", "", "Contact", ""], NAMED, PERSON, PERSON]
    batch = upload("a.csv", csv_bytes(rows))
    client.post(page(batch), {"action": "reread", "sheet": 0, "header_row": row})
    run_jobs()
    form = mapping_form(client, batch)
    assert disabled(form)[2:] == [True, True]
    if row == 1:
        assert shows_no_secret(client, batch)


def test_a_word_such_as_card_in_the_data_locks_nothing():
    headings = ["Name", "Phone", "Reason", "Notes"]
    person = ["Kevin Ray", "", "Card on file", "paid by card"]
    assert mapping.locked_columns([["Card payments"], headings, person], 1) == [False] * 4
    assert read.guess_header([["Card payments"], headings, person]) == 1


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


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"


def zipped(parts):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def workbook(*sheets):
    """A minimal .xlsx. Each sheet is (its name, what is inside <worksheet>)."""

    def rels(*targets):
        links = "".join(
            f'<Relationship Id="rId{n}" Type="{OFFICE}/{kind}" Target="{target}"/>'
            for n, (kind, target) in enumerate(targets, 1)
        )
        return f'<Relationships xmlns="{PACKAGE}">{links}</Relationships>'

    numbered = list(enumerate(sheets, 1))
    named = "".join(
        f'<sheet name="{name}" sheetId="{n}" r:id="rId{n}"/>' for n, (name, _) in numbered
    )
    parts = {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>'
        ),
        "_rels/.rels": rels(("officeDocument", "xl/workbook.xml")),
        "xl/workbook.xml": (
            f'<workbook xmlns="{MAIN}" xmlns:r="{OFFICE}"><sheets>{named}</sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": rels(
            *(("worksheet", f"worksheets/sheet{n}.xml") for n, _ in numbered)
        ),
    }
    for n, (_, inside) in numbered:
        parts[f"xl/worksheets/sheet{n}.xml"] = f'<worksheet xmlns="{MAIN}">{inside}</worksheet>'
    return zipped(parts)


def ods():
    """A minimal OpenDocument spreadsheet, which calamine would also open."""
    office = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    table = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
    text = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    content = (
        f'<office:document-content xmlns:office="{office}" xmlns:table="{table}" '
        f'xmlns:text="{text}"><office:body><office:spreadsheet><table:table table:name="S">'
        '<table:table-row><table:table-cell office:value-type="string"><text:p>Phone</text:p>'
        "</table:table-cell></table:table-row></table:table></office:spreadsheet></office:body>"
        "</office:document-content>"
    )
    manifest = '<m:manifest xmlns:m="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>'
    return zipped(
        {
            "mimetype": "application/vnd.oasis.opendocument.spreadsheet",
            "META-INF/manifest.xml": manifest,
            "content.xml": content,
        }
    )


def two_sheets():
    """A minimal workbook: a cover sheet, then the list."""

    def rows(*cells):
        return "<sheetData>{}</sheetData>".format(
            "".join(
                "<row>"
                + "".join(f'<c t="inlineStr"><is><t>{v}</t></is></c>' for v in row)
                + "</row>"
                for row in cells
            )
        )

    person = ["Ann", "904-555-0100", "a@example.com"]
    return workbook(
        ("Cover", rows(["Made for the office"])),
        ("Calls", rows(["Name", "Phone", "Email"], person)),
    )


def test_only_spreadsheets_are_taken(client, manager):
    assert "Choose a .csv, .xlsx or .xls" in refused(client, "list.pdf", b"%PDF-1.4")


def test_a_file_over_10_mb_is_refused(client, manager):
    assert "over 10 MB" in refused(client, "big.csv", b"a" * (read.MAX_BYTES + 1))
    read.check_size(b"a" * read.MAX_BYTES, "big.csv")


def packed(size, *, declared=None):
    """A small zip that unpacks to `size` bytes, saying it unpacks to `declared`."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", "")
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
    read.check_size(packed(5 * 1024 * 1024), "a.xlsx")


def test_bytes_after_a_zip_do_not_get_it_past_the_checks(client, manager):
    """Python's zipfile gives up on a zip followed by 64 KB; calamine reads it all the same."""
    data = packed(read.MAX_UNZIPPED + 1) + bytes(65536)
    assert "not an .xlsx file" in refused(client, "bomb.xlsx", data)


@pytest.mark.parametrize(
    ("name", "data", "why"),
    [
        ("list.xlsx", ods(), "not an .xlsx file"),
        ("locked.xlsx", bytes.fromhex("d0cf11e0a1b11ae1") + bytes(600), "locked with a password"),
        ("broken.xlsx", b"not a workbook at all", "not an .xlsx file"),
        ("list.xls", two_sheets(), "not an Excel 97-2003 file"),
    ],
)
def test_a_file_that_is_not_what_its_name_says_is_refused(client, manager, name, data, why):
    assert why in refused(client, name, data)


def stretching(to, quote='"'):
    dimension = f"<dimension ref={quote}A1:{to}{quote}/>"
    return workbook(("S", f"{dimension}<sheetData/>"))


@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_sheet_that_stretches_far_past_its_data_is_refused(client, manager, quote):
    data = stretching("T1048576", quote)
    assert "stretches to cell T1048576" in refused(client, "stray.xlsx", data)
    read.check_size(stretching("GR50001"), "a.xlsx")  # headings and 50,000 rows of 200 columns


def test_a_sheet_that_needs_too_much_memory_stops_only_its_reader(upload):
    """A sheet need not say how far it stretches, so the reading itself has a hard limit."""
    rows = (
        '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Phone</t></is></c></row>'
        '<row r="1048576"><c r="T1048576" t="inlineStr"><is><t>x</t></is></c></row></sheetData>'
    )
    batch = upload("far.xlsx", workbook(("S", rows)))  # 21 million cells, two of them filled
    assert batch.status == "failed"
    assert "too much memory" in batch.error
    assert upload("calls.xlsx").status == "uploaded"  # the next file is read


def test_a_dimension_with_endless_letters_is_refused_at_once():
    data = stretching("A" * 200_000 + "0")
    started = time.perf_counter()
    with pytest.raises(read.Unreadable, match="stretches"):
        read.check_size(data, "a.xlsx")
    assert time.perf_counter() - started < 2  # it took 11 s, in the web process


def test_a_long_cell_is_cut_short():
    data = csv_bytes([["Name", "Phone", "Info"], ["Ann", "9045550100", "x" * 100_000]])
    assert read.read(data, "a.csv")[1] == ["Ann", "9045550100", "x" * read.MAX_CELL]
    assert read.MAX_CELL == 5000


def test_a_file_that_holds_too_much_text_is_refused(upload):
    """A few hundred KB of repeated text took 650 MB of the process that asked for the rows."""
    cell = '<c t="inlineStr"><is><t>{}</t></is></c>'.format("x" * read.MAX_CELL)
    cells = read.MAX_TEXT // read.MAX_CELL + 10
    rows = "".join(f"<row>{cell * 10}</row>" for _ in range(cells // 10))
    batch = upload("fat.xlsx", workbook(("S", f"<sheetData>{rows}</sheetData>")))
    assert batch.status == "failed"
    assert "too much text" in batch.error


@pytest.mark.parametrize(
    "work",
    [
        lambda cell: mapping.suggest("Info", [cell]),
        mapping.emails_in,
        parsing._name_in,
    ],
)
def test_a_long_cell_without_spaces_costs_next_to_nothing(work):
    started = time.perf_counter()
    work("x" * 60_000)
    assert time.perf_counter() - started < 1  # the patterns took over 5 s on this


def test_addresses_are_still_found_in_a_long_list_without_spaces():
    cell = "a@example.com,b@example.com;" * 40 + "<c@example.com>"
    assert mapping.emails_in(cell) == ["a@example.com", "b@example.com", "c@example.com"]


def test_a_workbook_of_more_than_50_sheets_is_refused(upload):
    batch = upload("many.xlsx", workbook(*((f"s{n}", "<sheetData/>") for n in range(51))))
    assert batch.status == "failed"
    assert "more than 50 sheets" in batch.error


def test_one_reading_process_finds_the_first_filled_sheet(upload, run_jobs, monkeypatch):
    person = '<sheetData><row><c t="inlineStr"><is><t>Phone</t></is></c></row></sheetData>'
    empty = [(f"s{n}", "<sheetData/>") for n in range(5)]
    batch = upload("late.xlsx", workbook(*empty, ("Calls", person)), work=False)
    started, real = [], subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: started.append(1) or real(*a, **k))
    run_jobs()
    batch.refresh_from_db()
    assert batch.mapping_used == {"sheet": 5, "header_row": 1}
    assert len(started) == 1  # it was one for the names and one for each sheet


def test_only_one_reading_process_runs_at_a_time(monkeypatch):
    """Each may take 768 MiB: eight refreshes of a mapping page took 1.9 GB."""
    real, guard, running, seen = subprocess.run, threading.Lock(), [], []

    def slow(*args, **kwargs):
        with guard:
            running.append(1)
            seen.append(len(running))
        time.sleep(0.2)
        try:
            return real(*args, **kwargs)
        finally:
            with guard:
                running.pop()

    monkeypatch.setattr(subprocess, "run", slow)
    args = (b"Phone\r\n9045550100\r\n", "a.csv")
    threads = [threading.Thread(target=read.read, args=args) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert seen == [1, 1, 1, 1]


def test_the_web_says_busy_while_another_file_is_read(upload, client, monkeypatch):
    batch = upload("calls.xlsx")
    data = {"action": "preview", "headings": mapping_form(client, batch).sheet.signature}
    monkeypatch.setattr(read, "WEB_WAIT", 0.2)
    with read.turn():  # as another reader holds it
        response = client.get(page(batch))
        assert "reading another file" in response.content.decode()
        assert "form" not in response.context
        for post in (data, {"action": "reread", "sheet": 0, "header_row": 5}):
            response = client.post(page(batch), post, follow=True)
            assert "reading another file" in response.content.decode()
    batch.refresh_from_db()
    assert (batch.status, batch.error) == ("uploaded", "")
    assert batch.mapping_used == {"sheet": 0, "header_row": 4}  # nothing was changed
    assert client.get(page(batch)).context["form"]  # and now it opens


class _Held(HTMLParser):
    """What the page that holds a choice would send when its button is pressed."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.data, self.form, self.kept = {}, {}, False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.form = {}
        elif tag == "input" and attrs.get("type") == "hidden":
            self.form.setdefault(attrs["name"], []).append(attrs.get("value") or "")
        elif tag == "button" and attrs.get("name") == "action" and "headings" in self.form:
            self.data = self.form | {"action": [attrs["value"]]}
            self.data.pop("csrfmiddlewaretoken", None)


@pytest.mark.parametrize("action", ["preview", "values"])
def test_what_was_chosen_is_kept_while_another_file_is_read(upload, client, monkeypatch, action):
    batch = upload("calls.xlsx")
    form = mapping_form(client, batch)
    columns = offered(form) | {"Reason": "tag", "Bill To": "company"}  # not what was offered
    data = {"action": action, "headings": form.sheet.signature}
    data |= {f"column_{i}": columns[name] for i, name in enumerate(form.sheet.names)}
    data |= {"rule_column": "reason", "rule_values": ["equipment rental", "tow"]}
    monkeypatch.setattr(read, "WEB_WAIT", 0.2)
    with read.turn():  # as another reader holds it
        response = client.post(page(batch), data)
    html = response.content.decode()
    assert response.status_code == 200
    assert "reading another file" in html
    batch.refresh_from_db()
    assert batch.status == "uploaded"  # nothing was done yet

    held = _Held(html).data
    sent = {name: value if isinstance(value, list) else [value] for name, value in data.items()}
    assert held == sent  # every column, the rule and each tick, and the button that was pressed
    response = client.post(page(batch), held)  # "Try again", now that it is free
    if action == "preview":
        assert response.status_code == 302
        saved = ImportMapping.objects.get()
        assert (saved.columns["reason"], saved.columns["bill to"]) == ("tag", "company")
        assert saved.row_rules == {"column": "reason", "values": ["equipment rental", "tow"]}
    else:
        again = response.context["form"]
        assert (again["rule_column"].value(), again["rule_values"].value()) == (
            "reason",
            ["equipment rental", "tow"],
        )
        assert offered(again)["Bill To"] == "company"


def test_the_worker_waits_for_its_turn(upload, run_jobs):
    batch = upload("calls.xlsx", work=False)
    held, release = threading.Event(), threading.Event()

    def other():
        with read.turn():
            held.set()
            release.wait(30)

    thread = threading.Thread(target=other)
    thread.start()
    assert held.wait(30)
    threading.Timer(1.0, release.set).start()
    started = time.perf_counter()
    run_jobs()
    thread.join(timeout=30)
    assert time.perf_counter() - started >= 0.9
    batch.refresh_from_db()
    assert (batch.status, batch.error) == ("uploaded", "")
    assert batch.mapping_used == {"sheet": 0, "header_row": 4}


def test_the_web_pages_are_given_a_summary_and_not_the_rows(upload, client, submit, monkeypatch):
    long = "n" * 1000
    rows = [["Name", "Phone", "Notes"], *[[f"Ann {n}", "9045550100", long] for n in range(40)]]
    batch = upload("a.csv", csv_bytes(rows))
    asked, real = [], read._apart
    monkeypatch.setattr(
        read, "_apart", lambda action, *a, **k: asked.append(action) or real(action, *a, **k)
    )
    sheet = mapping_form(client, batch).sheet
    assert (sheet.count, len(sheet.samples[0]), len(sheet.samples[2][0])) == (40, 5, 300)
    submit(batch, rule="all", work=False)
    assert set(asked) == {"look"}


def test_blank_lines_of_a_csv_are_not_built_into_rows(monkeypatch):
    monkeypatch.setattr(read, "MEMORY_LIMIT", 256 * 1024 * 1024)
    data = b"Name,Phone\n\nAnn,9045550100\n" + b"\n" * 5_000_000
    assert read.read(data, "a.csv") == [["Name", "Phone"], ["", ""], ["Ann", "9045550100"]]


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
        ("broken.xlsx", zipped({"xl/workbook.xml": "junk"}), "could not be read as a spreadsheet"),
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


# A19: column mapping and the rentals-only rule

RENTALS = ("reason", ["equipment rental"])
PRIVATE = ["Driver License #", "Plate", "VIN", "DOB"]


def mapping_form(client, batch):
    return client.get(page(batch) + "?step=map").context["form"]


def offered(form):
    """{heading: target} as the screen proposes it."""
    return {name: form[f"column_{i}"].value() for i, name in enumerate(form.sheet.names)}


@pytest.fixture
def submit(client, run_jobs):
    """Press Preview on the mapping screen as it is offered, with the given changes."""

    def send(batch, rule=RENTALS, change=None, *, work=True):
        form = mapping_form(client, batch)
        columns = offered(form) | (change or {})
        data = {"action": "preview", "headings": form.sheet.signature}
        data |= {f"column_{i}": columns[name] for i, name in enumerate(form.sheet.names)}
        if rule == "all":
            data["rule_all"] = "on"
        elif rule:
            data["rule_column"], data["rule_values"] = rule
        response = client.post(page(batch), data)
        if work:
            run_jobs()
            batch.refresh_from_db()
        return response

    return send


@pytest.mark.parametrize(
    "heading",
    ["Driver License #", "Licence No", "Credit Card", "VIN", "Vehicle Vin", "Plate", "DOB",
     "Date of Birth", "D.O.B.", "SSN", "Social Security", "DL #", "D/L", "Lic No"],
)  # fmt: skip
def test_private_headings_are_locked(heading):
    assert mapping.locked(heading)
    assert mapping.suggest(heading, ["904-555-0100"]) == "ignore"  # whatever is in them


@pytest.mark.parametrize("heading", ["Phone", "Contact Name", "Notes", "Reason", "Bill To"])
def test_other_headings_are_not_locked(heading):
    assert not mapping.locked(heading)


def test_targets_are_suggested_from_headings_and_cells():
    assert mapping.suggest("Phone (2)", []) == "phone"
    assert mapping.suggest("E-mail Address", []) == "email"
    numbers = ["904-555-0100", "(904) 555-0101", "n/a"]
    assert mapping.suggest("Reach at", numbers) == "phone"
    assert mapping.suggest("Customer", numbers) == "phone"  # a vague heading: the cells decide
    assert mapping.suggest("Customer", ["Ann Lee", "Bo Ray"]) == "full_name"
    assert mapping.suggest("Misc", ["a@example.com", "b@example.com"]) == "email"
    assert mapping.suggest("Misc", ["Ann 904-555-0100", "bo@example.com call"]) == "contact_text"
    assert mapping.suggest("Call #", ["1001", "1002"]) == "ignore"
    assert mapping.suggest("Date", ["2026-01-24", "2026-01-25"]) == "ignore"


def test_the_mapping_screen_offers_targets_and_hides_private_cells(upload, client):
    batch = upload("calls.xlsx")
    response = client.get(page(batch))
    columns = offered(response.context["form"])
    assert columns == {
        "Call #": "ignore", "Date": "ignore", "Reason": "ignore", "Bill To": "ignore",
        "Contact Name": "full_name", "Phone": "phone", "Alternate Phone": "phone",
        "Email": "email", "Company": "company", "Driver License #": "ignore", "Plate": "ignore",
        "VIN": "ignore", "DOB": "ignore", "Notes": "note",
    }  # fmt: skip
    html = response.content.decode()
    assert "marcus.bell@example.com" in html  # a sample
    for secret in ("B1001-555-00", "FAKE1001", "1FAKEVIN000001001", "1980-02-03"):
        assert secret not in html
    assert html.count("Never read") == 4


def test_private_columns_cannot_be_mapped_or_used_as_the_rule(upload, submit, client):
    batch = upload("calls.xlsx")
    form = mapping_form(client, batch)
    for name in PRIVATE:
        assert form.fields[f"column_{HEADINGS.index(name)}"].disabled
        assert name not in dict(form.fields["rule_column"].choices).values()

    submit(batch, change=dict.fromkeys(PRIVATE, "note"))  # posted anyway
    assert batch.status == "ready"
    saved = ImportMapping.objects.get()
    assert [saved.columns[name.casefold()] for name in PRIVATE] == ["ignore"] * 4
    stored = str(list(ImportRow.objects.values_list("raw", flat=True)))
    assert "FAKEVIN" not in stored
    assert "1980-02-03" not in stored

    response = submit(batch, rule=("vin", ["1fakevin000001001"]))  # mapped before: a new try
    html = response.content.decode()
    assert "Say which rows are rentals" in html  # the mapping page again, with its errors
    assert response.context["form"]["rule_column"].errors
    assert "FAKEVIN" not in html


def test_the_rental_values_of_the_rule_column_are_listed(upload, client):
    batch = upload("calls.xlsx")
    form = mapping_form(client, batch)
    data = {"action": "values", "headings": form.sheet.signature, "rule_column": "reason"}
    data |= {f"column_{i}": target for i, target in enumerate(offered(form).values())}
    response = client.post(page(batch), data)
    assert response.context["form"].fields["rule_values"].choices == [
        ("", "(empty) (1 row)"),
        ("equipment rental", "Equipment Rental (10 rows)"),
        ("impound", "Impound (1 row)"),
        ("tow", "Tow (1 row)"),
    ]
    assert not response.context["form"].errors  # asking for values is not submitting


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        (None, "Say which rows are rentals"),
        (("reason", []), "Tick the values that are rentals"),
        (("reason", ["tow "]), "Show the values of this column"),
    ],
)
def test_the_row_rule_is_mandatory(upload, submit, rule, why):
    batch = upload("calls.xlsx")
    response = submit(batch, rule=rule)
    assert why in response.content.decode()
    assert batch.status == "uploaded"
    assert not ImportRow.objects.exists()


def test_a_column_to_reach_people_by_is_required(upload, submit):
    batch = upload("calls.xlsx")
    change = dict.fromkeys(["Phone", "Alternate Phone", "Email"], "ignore")
    assert "holds a phone number or an email" in submit(batch, change=change).content.decode()
    assert batch.status == "uploaded"


def test_excluded_rows_store_nothing_and_others_only_mapped_columns(upload, submit):
    batch = upload("calls.xlsx")
    submit(batch)
    assert (batch.status, batch.error) == ("ready", "")
    rows = {row.row_number: row for row in batch.rows.all()}
    assert sorted(rows) == [*range(5, 16), 17, 18]  # spreadsheet rows; 16 is empty
    for number in (6, 15, 18):  # tow, impound, no reason
        assert (rows[number].outcome, rows[number].raw, rows[number].parsed) == ("excluded", {}, {})
    assert rows[5].raw == {
        "Contact Name": "Marcus Bell",
        "Phone": "(904) 555-0110",
        "Email": "marcus.bell@example.com",
        "Company": "Bell Grading LLC",
        "Notes": "317G for a week",
    }
    assert batch.counts["excluded"] == 3
    stored = str(list(batch.rows.values_list("raw", "parsed")))
    for left_out in ("Tina Tow", "0111", "0118", "Owner Unknown", "0124"):
        assert left_out not in stored


def test_every_row_can_be_said_to_be_a_rental(upload, submit):
    batch = upload("calls.xlsx")
    submit(batch, rule="all")
    assert batch.counts["excluded"] == 0
    assert batch.rows.get(row_number=6).raw["Phone"] == "904-555-0111"


def test_reordered_headings_reuse_the_mapping(upload, submit, client):
    first = upload("calls.xlsx")
    submit(first, change={"Bill To": "tag", "Company": "ignore"})

    second = upload("calls_newer.csv")
    form = mapping_form(client, second)
    assert form.sheet.names != HEADINGS
    assert sorted(form.sheet.names) == sorted(HEADINGS)
    assert offered(form)["Bill To"] == "tag"
    assert offered(form)["Company"] == "ignore"  # not the suggestion
    assert offered(form)["Phone"] == "phone"
    assert form["rule_column"].value() == "reason"
    assert form["rule_values"].value() == ["equipment rental"]
    submit(second, rule=("reason", form["rule_values"].value()))
    assert ImportMapping.objects.count() == 1


def test_other_headings_are_filled_from_matching_names(upload, submit, client):
    submit(upload("calls.xlsx"), change={"Bill To": "tag"})
    other = upload("other.csv", csv_bytes([["bill to", "Phone", "Extra"], ["Cash", "", "x"]]))
    form = mapping_form(client, other)
    assert offered(form) == {"bill to": "tag", "Phone": "phone", "Extra": "ignore"}
    assert form["rule_column"].value() == ""  # the rule belongs to the headings it was made for


def test_another_row_can_hold_the_headings_and_is_remembered(upload, submit, client, run_jobs):
    rows = [["Fleet", "Call", "Report"], ["Who", "Ring", "Why"], ["Ann", "904-555-0100", "Rent"]]
    batch = upload("odd.csv", csv_bytes(rows))
    assert batch.mapping_used["header_row"] == 1  # wrong: the portal knows none of these names
    client.post(page(batch), {"action": "reread", "sheet": 0, "header_row": 2})
    run_jobs()
    assert mapping_form(client, batch).sheet.names == ["Who", "Ring", "Why"]
    submit(batch, rule=("why", ["rent"]), change={"Who": "full_name"})
    assert batch.rows.get().raw == {"Who": "Ann", "Ring": "904-555-0100"}

    again = upload("odd.csv", csv_bytes(rows))
    assert again.mapping_used["header_row"] == 2


def test_another_sheet_of_a_workbook_is_read_by_a_worker(upload, client, run_jobs, monkeypatch):
    batch = upload("two.xlsx", two_sheets())
    assert batch.mapping_used == {"sheet": 0, "header_row": 1}  # the first filled one
    response = client.get(page(batch))
    assert response.context["sheet_form"].fields["sheet"].choices == [(0, "Cover"), (1, "Calls")]
    opened, real = [], read._apart

    def spy(action, data, name, **options):
        opened.append(options.get("sheet"))
        return real(action, data, name, **options)

    monkeypatch.setattr(read, "_apart", spy)
    choice = {"action": "reread", "sheet": 1, "header_row": 1}
    response = client.post(page(batch), choice, follow=True)
    assert "A background job is working" in response.content.decode()
    assert 1 not in opened  # the web pages open only what a worker has read
    opened.clear()
    run_jobs()
    assert opened == [1]
    batch.refresh_from_db()
    assert batch.mapping_used == {"sheet": 1, "header_row": 1}
    assert batch.counts == {"rows": 1}
    assert mapping_form(client, batch).sheet.names == ["Name", "Phone", "Email"]


def test_a_choice_the_worker_cannot_read_keeps_what_was_read_before(upload, client, run_jobs):
    batch = upload("two.xlsx", two_sheets())
    client.post(page(batch), {"action": "reread", "sheet": 1, "header_row": 9})
    run_jobs()
    batch.refresh_from_db()
    assert (batch.status, batch.error) == ("failed", "The sheet has no row 9.")
    response = client.get(page(batch))
    assert "The sheet has no row 9." in response.content.decode()
    assert response.context["sheet"].names == ["Made for the office"]  # the earlier choice
    client.post(page(batch), {"action": "reread", "sheet": 1, "header_row": 1})
    run_jobs()
    assert mapping_form(client, batch).sheet.names == ["Name", "Phone", "Email"]


def test_a_form_for_other_headings_is_refused(upload, client):
    batch = upload("calls.xlsx")
    data = {"action": "preview", "headings": "x" * 64, "rule_all": "on", "column_5": "phone"}
    response = client.post(page(batch), data, follow=True)
    assert "not the ones shown" in response.content.decode()
    assert not ImportMapping.objects.exists()


def test_a_finished_import_cannot_be_mapped_again(upload, client):
    batch = upload("calls.xlsx")
    ImportBatch.objects.filter(pk=batch.pk).update(status="done")
    response = client.post(page(batch), {"action": "preview"}, follow=True)
    assert "Nothing was changed" in response.content.decode()


# A20: the preview


def contact(first="", last="", *, phones=(), emails=(), **fields):
    made = Contact.objects.create(first_name=first, last_name=last, **fields)
    for kind, values in (("phone", phones), ("email", emails)):
        for value in values:
            add_method(made, kind, value)
    return made


def stop(phone, reason="sms_stop", scope="all"):
    consent.withdraw("sms", phone, reason, scope, consent.Source.STAFF)


@pytest.fixture
def on_file(db):
    """What the portal already holds, so that calls.xlsx yields every outcome and flag."""
    stop("9045550116")
    return {
        "dana": contact("Dana", "Ortiz", phones=["9045550112"]),  # gets an email
        "pat": contact("Pat", "Existing", phones=["9045550113"], emails=["pat@example.com"]),
        "phone_owner": contact("Mona", "One", phones=["9045550114"]),
        "email_owner": contact("Otto", "Two", emails=["other@example.com"]),
        "bob": contact("Bob", "Lee", phones=["9045550117"]),
    }


def judged(batch):
    return {row.row_number: (row.outcome, row.flags) for row in batch.rows.all()}


def test_one_fixture_yields_every_outcome_and_flag(upload, submit, on_file, client):
    before = (Contact.objects.count(), ContactMethod.objects.count(), ConsentEvent.objects.count())
    batch = upload("calls.xlsx")
    submit(batch)
    assert (batch.status, batch.error) == ("ready", "")
    assert judged(batch) == {
        5: ("new", []),
        6: ("excluded", []),
        7: ("update", []),  # an email for Dana
        8: ("duplicate", []),  # Marcus again
        9: ("duplicate", []),  # nothing to add
        10: ("held", ["invalid_phone", "invalid_email"]),
        11: ("held", ["conflict"]),  # phone and email of two people
        12: ("new", ["invalid_email"]),
        13: ("new", ["opted_out"]),
        14: ("update", ["conflict"]),  # Robert, on file as Bob
        15: ("excluded", []),
        17: ("new", []),
        18: ("excluded", []),
    }
    assert batch.counts == {
        "rows": 13,
        "excluded": 3,
        "new": 4,
        "update": 2,
        "duplicate": 2,
        "held": 2,
        "flags": {"invalid_phone": 1, "invalid_email": 2, "opted_out": 1, "conflict": 2},
    }
    mixed = batch.rows.get(row_number=11)
    assert mixed.conflicts == [
        {"field": "contacts", "ids": [on_file["phone_owner"].pk, on_file["email_owner"].pk]}
    ]
    assert batch.rows.get(row_number=14).conflicts == [
        {"field": "first_name", "current": "Bob", "imported": "Robert"}
    ]
    # The preview writes nothing outside its own rows.
    assert before == (
        Contact.objects.count(),
        ContactMethod.objects.count(),
        ConsentEvent.objects.count(),
    )
    assert not batch.rows.exclude(contact=None).exists()

    html = client.get(page(batch)).content.decode()
    for words in ("New: 4", "Update: 2", "Duplicate: 2", "Held: 2", "Left out: 3", "Opted out: 1"):
        assert words in html
    assert "the portal has “Bob”, the file “Robert”" in html
    held = client.get(page(batch) + "?outcome=held").context["page"]
    assert [row.row_number for row in held] == [10, 11]
    flagged = client.get(page(batch) + "?flag=opted_out").context["page"]
    assert [row.row_number for row in flagged] == [13]
    assert client.get(page(batch) + "?outcome=junk&flag=junk&p=junk").status_code == 200


def test_parsed_values_are_normalised(upload, submit):
    batch = upload("calls.xlsx")
    submit(batch)
    jose = batch.rows.get(row_number=17).parsed
    assert jose["phones"] == [
        {"value": "+19045550119", "typed": "+19045550119"},
        {"value": "+19045550120", "typed": "+19045550120"},
    ]
    assert (jose["first_name"], jose["last_name"]) == ("José", "Peña")
    marcus = batch.rows.get(row_number=5).parsed
    assert marcus["phones"] == [{"value": "+19045550110", "typed": "(904) 555-0110"}]
    assert marcus["company"] == "Bell Grading LLC"
    assert marcus["notes"] == "317G for a week"


def test_the_preview_of_a_changed_mapping_replaces_the_rows(upload, submit):
    batch = upload("calls.xlsx")
    submit(batch)
    submit(batch, rule="all", change={"Notes": "ignore"})
    assert batch.counts["excluded"] == 0
    assert batch.rows.count() == 13
    assert batch.rows.get(row_number=5).parsed["notes"] == ""


@pytest.mark.parametrize(
    ("columns", "cells", "parsed"),
    [
        (
            {"info": "contact_text"},
            {"Info": "Ann Lee, cell (904) 555-0100 ann@example.com"},
            {"first_name": "Ann", "last_name": "Lee", "company": ""},
        ),
        ({"who": "full_name"}, {"Who": "Lee, Ann"}, {"first_name": "Ann", "last_name": "Lee"}),
        ({"who": "full_name"}, {"Who": "Acme Grading Co."}, {"company": "Acme Grading Co."}),
        ({"who": "full_name"}, {"Who": "Cher"}, {"first_name": "Cher", "last_name": ""}),
        (
            {"f": "first_name", "who": "full_name"},
            {"F": "Annie", "Who": "Ann Lee"},
            {"first_name": "Annie", "last_name": ""},  # a name column wins
        ),
        ({"t": "tag"}, {"T": "vip; repeat, vip"}, {"tags": ["vip", "repeat"]}),
        ({"a": "note", "b": "note"}, {"A": "one", "B": "two"}, {"notes": "one\ntwo"}),
    ],
)
def test_parse(columns, cells, parsed):
    got, flags = parse(cells, columns)
    assert {key: got[key] for key in parsed} == parsed
    assert flags == []


def test_parse_free_text_and_extensions():
    parsed, _ = parse(
        {"Info": "call 904-555-0100 ext 7 or a@example.com"}, {"info": "contact_text"}
    )
    assert parsed["phones"] == [
        {"value": "+19045550100", "typed": "+19045550100 ext. 7"},
    ]
    assert parsed["emails"] == [{"value": "a@example.com", "typed": "a@example.com"}]
    assert parsed["first_name"] == ""  # "call" is a label, not a name
    parsed, _ = parse({"P": "904-555-0100 x12"}, {"p": "phone"})
    assert parsed["phones"] == [{"value": "+19045550100", "typed": "904-555-0100 x12"}]
    assert parse({"P": "n/a", "E": "none"}, {"p": "phone", "e": "email"})[1] == [
        "invalid_phone",
        "invalid_email",
    ]


def row(number, phones=(), emails=(), **parsed):
    empty = {"first_name": "", "last_name": "", "company": "", "notes": "", "tags": []}
    addresses = {
        "phones": [{"value": value, "typed": value} for value in phones],
        "emails": [{"value": value, "typed": value} for value in emails],
    }
    return ImportRow(row_number=number, parsed=empty | addresses | parsed)


def test_outcomes_of_rows_that_lean_on_each_other(db):
    ann = contact("Ann", phones=["9045550100"])
    contact("Bo", phones=["9045550101"])
    rows = [
        row(1, ["+19045550102"], first_name="Cy"),  # new
        row(2, ["+19045550102"], ["cy@example.com"]),  # the same person, with an email
        row(3, [], ["cy@example.com"], first_name="Si"),  # found by that email: another name
        row(4, ["+19045550100", "+19045550101"]),  # two people's numbers
        row(5, ["+19045550102", "+19045550100"]),  # a person of the file and one on file
        row(6, ["+19045550100"], tags=["vip"]),  # a tag is something to add
        row(7),  # nothing to reach them by
    ]
    judge(rows)
    assert [(r.outcome, r.flags) for r in rows] == [
        ("new", []),
        ("duplicate", []),
        ("duplicate", ["conflict"]),
        ("held", ["conflict"]),
        ("held", ["conflict"]),
        ("update", []),
        ("held", []),
    ]
    assert rows[4].conflicts == [{"field": "contacts", "ids": [ann.pk]}]


@pytest.mark.parametrize(("reason", "scope"), [("sms_stop", "all"), ("manual", "marketing")])
def test_any_opt_out_in_force_is_flagged(db, reason, scope):
    stop("9045550100", reason, scope)
    rows = [row(1, ["+19045550100"])]
    judge(rows)
    assert rows[0].flags == ["opted_out"]


def test_a_do_not_contact_person_is_flagged_on_any_address(db, make_user):
    ann = contact("Ann", phones=["9045550100"])
    do_not_contact(ann, make_user("Admin"))
    rows = [row(1, ["+19045550100"], ["new@example.com"])]
    judge(rows)
    assert rows[0].flags == ["opted_out"]


def test_a_merged_contact_is_found_as_its_keeper(db, make_user):
    keeper = contact("Ann", phones=["9045550100"])
    other = contact("Annie", emails=["ann@example.com"])
    merge(keeper, other, make_user("Admin"))
    rows = [row(1, ["+19045550100"], ["ann@example.com"])]
    judge(rows)
    assert (rows[0].outcome, rows[0].flags) == ("duplicate", [])  # one person, not two


# A21: commit, conflicts and the 30-day purge


@pytest.fixture
def commit(client, run_jobs):
    """Press Import on a previewed file and let the worker do it."""

    def send(batch):
        response = client.post(page(batch), {"action": "commit"}, follow=True)
        run_jobs()
        batch.refresh_from_db()
        return response

    return send


@pytest.fixture
def import_file(upload, submit, commit):
    """Upload, map as offered, preview and import. Returns the finished import."""

    def go(name, data=None, **mapped):
        batch = upload(name, data)
        submit(batch, **mapped)
        commit(batch)
        assert (batch.status, batch.error) == ("done", "")
        return batch

    return go


def everything():
    """All that an import could add to or change."""
    return (
        list(Contact.objects.order_by("pk").values_list(*match.FILLED_IF_EMPTY, "source_batch")),
        sorted(ContactMethod.objects.values_list("contact", "kind", "value", "is_primary")),
        [sorted(tag.name for tag in c.tags.all()) for c in Contact.objects.order_by("pk")],
        list(ConsentEvent.objects.order_by("pk").values_list("pk", flat=True)),
        list(Suppression.objects.order_by("pk").values_list("pk", "lifted_at")),
        list(ConsentState.objects.order_by("pk").values_list("pk", "status")),
    )


def named(first, last=""):
    return Contact.objects.get(first_name=first, last_name=last)


def values(contact):
    return sorted(contact.methods.values_list("value", flat=True))


def test_an_import_writes_contacts_and_no_consent(import_file, on_file, client, manager):
    *_, events, suppressions, states = everything()
    batch = import_file("calls.xlsx", change={"Bill To": "tag"})

    marcus = named("Marcus", "Bell")
    assert (marcus.company, marcus.notes, marcus.source, marcus.source_batch) == (
        "Bell Grading LLC",
        "317G for a week",
        "towbook",
        batch,
    )
    assert values(marcus) == ["+19045550110", "marcus.bell@example.com"]
    assert marcus.methods.filter(is_primary=True).count() == 2
    assert marcus.methods.get(kind="phone").raw == "(904) 555-0110"
    assert [tag.name for tag in marcus.tags.all()] == ["Cash"]
    assert values(named("José", "Peña")) == ["+19045550119", "+19045550120"]
    assert values(named("Rosa", "Diaz")) == ["+19045550115"]  # the bad email is left out
    dana = on_file["dana"]
    assert values(dana) == ["+19045550112", "dana@example.com"]
    assert dana.source_batch_id is None  # already a contact
    on_file["bob"].refresh_from_db()
    assert on_file["bob"].first_name == "Bob"  # not written over
    assert Contact.objects.count() == 5 + 4

    assert everything()[3:] == (events, suppressions, states)
    assert batch.committed_at is not None
    assert {k: v for k, v in batch.counts.items() if k != "flags"} == {
        "rows": 13,
        "excluded": 3,
        "new": 4,
        "update": 3,  # Pat too now: the file's "Bill To" gives a tag
        "duplicate": 1,
        "held": 2,
    }
    logged = ActivityEvent.objects.get(verb="import.committed")
    assert (logged.actor, logged.object_id) == (manager, str(batch.pk))
    assert logged.data["new"] == 4
    assert LogEntry.objects.get_for_object(marcus).filter(actor=manager).exists()
    html = client.get(page(batch)).content.decode()
    assert "4 new contacts" in html


def test_bad_values_are_flagged_and_rows_with_neither_held(import_file, on_file):
    batch = import_file("calls.xlsx")
    held = batch.rows.get(row_number=10)
    assert (held.outcome, held.flags, held.contact) == (
        "held",
        ["invalid_phone", "invalid_email"],
        None,
    )
    assert not Contact.objects.filter(first_name="Nobody").exists()
    assert not ContactMethod.objects.filter(value__contains="555-12").exists()
    assert batch.rows.get(row_number=12).flags == ["invalid_email"]
    # Mona's number with Otto's email: neither gets the other's.
    assert batch.rows.get(row_number=11).contact is None
    assert values(on_file["phone_owner"]) == ["+19045550114"]
    assert values(on_file["email_owner"]) == ["other@example.com"]


@pytest.mark.parametrize("name", FORMATS)
def test_the_same_file_twice_adds_nothing(import_file, on_file, name):
    import_file("calls.xlsx", change={"Bill To": "tag"})
    after_first = everything()
    again = import_file(name, change={"Bill To": "tag"})
    assert everything() == after_first
    assert (again.counts["new"], again.counts["update"]) == (0, 0)
    assert again.counts["duplicate"] == 8


def test_a_newer_reordered_export_adds_only_new_people(import_file, on_file):
    import_file("calls.xlsx")
    contacts = set(Contact.objects.values_list("pk", flat=True))
    methods = set(ContactMethod.objects.values_list("value", flat=True))
    newer = import_file("calls_newer.csv")
    added = Contact.objects.exclude(pk__in=contacts)
    assert sorted(str(c) for c in added) == ["Nina Newcomer", "O'Neil Ray"]
    assert set(ContactMethod.objects.values_list("value", flat=True)) - methods == {
        "+19045550121",
        "nina@example.com",
        "+19045550122",
    }
    assert (newer.counts["new"], newer.counts["update"]) == (2, 0)


def test_an_opted_out_person_stays_opted_out_after_a_reimport(import_file):
    stop("9045550116")
    import_file("calls.xlsx")
    named("Sam", "Stop").delete()
    import_file("calls.xlsx")
    assert values(named("Sam", "Stop")) == ["+19045550116"]  # back as a contact
    row = Suppression.objects.active("sms", "+19045550116").get()
    assert row.reason == "sms_stop"
    assert ConsentState.objects.get(address="+19045550116", purpose="marketing").status == (
        "withdrawn"
    )
    # The only consent rows are the STOP's own: the imports wrote none.
    assert set(ConsentEvent.objects.values_list("action", flat=True)) == {"withdrawn"}
    assert ConsentEvent.objects.count() == 2


def test_an_address_added_to_a_do_not_contact_person_is_opted_out(import_file, make_user):
    dana = contact("Dana", "Ortiz", phones=["9045550112"])
    do_not_contact(dana, make_user("Admin"))
    import_file("calls.xlsx")
    assert values(dana) == ["+19045550112", "dana@example.com"]
    assert Suppression.objects.active("email", "dana@example.com").get().reason == (
        "do_not_contact"
    )


def test_contacts_are_matched_again_when_written(upload, submit, commit, make_user):
    batch = upload("calls.xlsx")
    submit(batch)
    assert batch.counts["new"] == 8
    keeper = contact("Marcus", "Bell", phones=["9045550199"])
    typed_since = contact("Marcus", "B", phones=["9045550110"])
    merge(keeper, typed_since, make_user("Admin"))
    commit(batch)
    assert batch.counts["new"] == 7
    assert batch.rows.get(row_number=5).contact == keeper
    assert "marcus.bell@example.com" in values(keeper)


def test_an_import_that_stops_part_way_is_finished_by_running_it_again(
    upload, submit, commit, client, monkeypatch
):
    batch = upload("calls.xlsx")
    submit(batch)
    real = commit_job.add_method

    def fail_on_rosa(contact, kind, typed, actor=None):
        if "0115" in typed:
            raise RuntimeError("the database went away")
        return real(contact, kind, typed, actor)

    monkeypatch.setattr(commit_job, "ROWS_A_TRANSACTION", 2)
    monkeypatch.setattr(commit_job, "add_method", fail_on_rosa)
    commit(batch)
    assert batch.status == "ready"  # the button is there again
    assert "Something went wrong" in batch.error
    written = batch.rows.exclude(contact=None).count()
    assert written == 5  # three transactions of two: rows 5, 7, 8, 9 and 11 (10 is held)
    assert not Contact.objects.filter(first_name="Rosa").exists()

    monkeypatch.setattr(commit_job, "add_method", real)
    commit(batch)
    assert (batch.status, batch.error) == ("done", "")
    assert Contact.objects.filter(first_name="Marcus").count() == 1
    assert (batch.counts["new"], batch.counts["duplicate"]) == (8, 1)


def test_pressing_import_twice_queues_it_once(upload, submit, client):
    batch = upload("calls.xlsx")
    submit(batch)
    client.post(page(batch), {"action": "commit"})
    response = client.post(page(batch), {"action": "commit"}, follow=True)
    assert "Nothing was changed" in response.content.decode()
    assert ProcrastinateJob.objects.filter(task_name="imports.commit_import").count() == 1
    assert b'http-equiv="refresh"' in response.content


def test_a_file_not_yet_previewed_cannot_be_imported(upload, client):
    batch = upload("calls.xlsx")
    client.post(page(batch), {"action": "commit"})
    assert not ProcrastinateJob.objects.filter(task_name="imports.commit_import").exists()


def test_import_jobs_take_turns():
    jobs_of_imports = (tasks.preview_import, tasks.commit_import, tasks.purge)
    assert {job.lock for job in jobs_of_imports} == {"import"}


CONFLICTS = "/admin/imports/importbatch/conflicts/"


def renamed(*rows):
    """A CSV of (name, phone, email, company) rows."""
    return csv_bytes([["Name", "Phone", "Email", "Company"], *rows])


def test_differences_are_settled_on_the_conflicts_screen(import_file, client, upload):
    bob = contact("Bob", "Lee", phones=["9045550100"], company="Lee Land")
    same = ["Robert Lee", "9045550100", "", "Lee Grading"]
    batch = import_file("a.csv", renamed(same, same), rule="all")
    rows = list(batch.rows.all())
    assert [c["field"] for c in rows[0].conflicts] == ["first_name", "company"]
    html = client.get(CONFLICTS).content.decode()
    assert "the portal has “Bob”, the file “Robert”" in html
    assert "the portal has “Lee Land”, the file “Lee Grading”" in html

    def settle(field, choice, row=rows[0]):
        data = {"row": row.pk, "field": field, "choice": choice}
        return client.post(f"{CONFLICTS}?batch={batch.pk}", data, follow=True)

    settle("first_name", "use")
    settle("company", "keep")
    bob.refresh_from_db()
    assert (bob.first_name, bob.company) == ("Robert", "Lee Land")
    assert not ImportRow.objects.exclude(conflicts=[]).exists()  # both rows, one decision each
    assert "Nothing to settle" in client.get(CONFLICTS).content.decode()
    assert "already been settled" in settle("company", "use").content.decode()
    bob.refresh_from_db()
    assert bob.company == "Lee Land"
    logged = ActivityEvent.objects.filter(verb="import.conflict_resolved")
    assert sorted((e.data["field"], e.data["choice"]) for e in logged) == [
        ("company", "keep"),
        ("first_name", "use"),
    ]


def test_two_people_behind_a_row_can_be_merged_or_dismissed(import_file, client, make_user):
    mona = contact("Mona", phones=["9045550100"])
    otto = contact("Otto", emails=["otto@example.com"])
    data = renamed(["Mona", "9045550100", "otto@example.com", ""])
    batch = import_file("a.csv", data, rule="all")
    row = batch.rows.get()
    response = client.get(f"{CONFLICTS}?batch={batch.pk}")
    merge_page = f"/admin/contacts/contact/merge/?id={mona.pk}&id={otto.pk}"
    assert f'href="{merge_page.replace("&", "&amp;")}"' in response.content.decode()

    merge(mona, otto, make_user("Admin"))
    html = client.get(CONFLICTS).content.decode()
    assert "Merge them" not in html  # one person now
    client.post(CONFLICTS, {"row": row.pk, "field": "contacts", "choice": "dismiss"})
    row.refresh_from_db()
    assert row.conflicts == []
    assert client.get(f"{CONFLICTS}?batch=junk").status_code == 200


def test_staff_cannot_settle_conflicts(import_file, client, sign_in):
    bob = contact("Bob", phones=["9045550100"])
    batch = import_file("a.csv", renamed(["Robert", "9045550100", "", ""]), rule="all")
    sign_in("Staff")
    data = {"row": batch.rows.get().pk, "field": "first_name", "choice": "use"}
    assert client.post(CONFLICTS, data).status_code == 403
    bob.refresh_from_db()
    assert bob.first_name == "Bob"


def test_a_preview_has_nothing_to_settle_yet(upload, submit, client):
    contact("Bob", phones=["9045550100"])
    batch = upload("a.csv", renamed(["Robert", "9045550100", "", ""]))
    submit(batch, rule="all")
    assert "Nothing to settle" in client.get(CONFLICTS).content.decode()


def test_a_merge_moves_the_import_rows_to_the_contact_kept(import_file, make_user):
    batch = import_file("a.csv", renamed(["Ann", "9045550100", "", ""]), rule="all")
    ann = batch.rows.get().contact
    keeper = contact("Annie", phones=["9045550101"])
    merge(keeper, ann, make_user("Admin"))
    assert batch.rows.get().contact == keeper


def aged(batch, days):
    ImportBatch.objects.filter(pk=batch.pk).update(ts=timezone.now() - timedelta(days=days))
    return batch


def test_file_and_cells_are_removed_after_30_days(import_file, upload, submit, client, run_jobs):
    contact("Bob", phones=["9045550100"])
    done = import_file("a.csv", renamed(["Robert", "9045550100", "", ""]), rule="all")
    waiting = upload("calls.xlsx")
    submit(waiting)
    young = upload("calls.xls")
    files = [Path(batch.file.path) for batch in (done, waiting, young)]
    aged(done, 31), aged(waiting, 31), aged(young, 29)

    jobs.defer(tasks.purge, timestamp=0)  # the daily run
    run_jobs()

    assert [file.exists() for file in files] == [False, False, True]
    for batch in (done, waiting, young):
        batch.refresh_from_db()
    old = ImportRow.objects.filter(batch__in=[done, waiting])
    assert {(str(r.raw), str(r.parsed), str(r.conflicts)) for r in old} == {("{}", "{}", "[]")}
    assert (done.status, bool(done.file)) == ("done", False)
    assert waiting.status == "failed"
    assert "Removed after 30 days" in waiting.error
    assert young.status == "uploaded"
    assert Contact.objects.filter(first_name="Bob").exists()  # contacts stay
    for batch in (done, waiting):
        assert client.get(page(batch)).status_code == 200
    html = client.get(page(done)).content.decode()
    assert "removed after 30 days" in html
    assert ActivityEvent.objects.filter(verb="import.purged").count() == 2
    assert services.purge() == 0  # once
