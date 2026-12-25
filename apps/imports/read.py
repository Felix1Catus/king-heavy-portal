"""Reading an uploaded spreadsheet (backend.md section 6, steps 1 to 3). No database here.

A sheet comes out as rows of text, one list per spreadsheet row, so row 1 is rows[0].

A file is parsed in a process of its own with a hard memory limit, and this module is that process
too (see _apart). calamine takes memory for every cell from A1 to the last one used, and nothing in
a file has to say truthfully where that is. Only one such process runs at a time (see turn). The
jobs ask it for rows (read, first), the web pages only for what they show (look, sheet_names).
"""

import contextlib
import csv
import fcntl
import hashlib
import io
import itertools
import json
import logging
import re
import resource
import subprocess
import sys
import time as clock
import zipfile
from datetime import date, datetime, time
from pathlib import Path, PurePath

from python_calamine import CalamineWorkbook

from . import mapping

EXTENSIONS = (".csv", ".xlsx", ".xls")
MAX_BYTES = 10 * 1024 * 1024
MAX_UNZIPPED = 100 * 1024 * 1024
MAX_ROWS = 50_000  # below the headings
MAX_COLUMNS = 200
MAX_SHEETS = 50
MAX_CELL = 5_000  # characters; the rest of a longer cell is dropped
# Characters of one sheet. 50,000 rows of 30 columns of an export are 20 million.
MAX_TEXT = 30_000_000
HEADER_SEARCH = 20
SAMPLE = 300  # characters of a sample shown on the mapping page
WEB_WAIT = 5  # seconds a page waits for the reading process of another file
_SUGGEST_FROM = 50  # cells of a column that its suggested target goes by
_LOCK = ".reading.lock"
# calamine holds every cell from A1 to the last one used, blank or not.
MAX_CELLS = (MAX_ROWS + HEADER_SEARCH) * MAX_COLUMNS
_EXTENT = re.compile(rb"""<(?:\w+:)?dimension ref=["'][A-Z]+\d+:([A-Z]+)(\d+)["']""")
_OLE2 = bytes.fromhex("d0cf11e0a1b11ae1")  # how every Excel 97-2003 file starts
# Of the reading process. MAX_CELLS mostly empty cells take 430 MB, and the server has 2 GB.
MEMORY_LIMIT = 768 * 1024 * 1024
TIME_LIMIT = 120  # seconds
_OUT_OF_MEMORY = 3  # exit status of the reading process
TOO_BIG = (
    "Reading the file takes too much memory, or it is damaged. Delete the empty rows and columns "
    "far below or beside the data, then save it again."
)
_ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


class Unreadable(Exception):
    """A file that cannot be imported. The message is shown to the person who uploaded it."""


class Busy(Unreadable):
    """Another file is being read. Nothing is wrong with this one."""


def _check_extent(start_of_sheet):
    """Refuse, before calamine allocates it, a sheet with something far below or beside its data."""
    if found := _EXTENT.search(start_of_sheet):
        letters, digits = found[1], found[2]
        # A cell's name has at most 3 letters and 7 digits. Longer ones are not turned into
        # numbers: a few hundred thousand letters take minutes.
        real = len(letters) <= 3 and len(digits) <= 7
        column = 0
        for letter in letters if real else b"":
            column = column * 26 + letter - ord("A") + 1
        if not real or column * int(digits) > MAX_CELLS:
            last = (letters[:10] + digits[:10]).decode()
            raise Unreadable(
                f"A sheet stretches to cell {last}. Delete the empty rows and columns far below "
                "or beside the data, then save it again."
            )


def check_size(data, file_name):
    """What is checked without parsing: the size, the kind of file and what it unpacks to.

    calamine goes by the content, not the name, so an Excel file must be what its name says.
    """
    if len(data) > MAX_BYTES:
        raise Unreadable("The file is over 10 MB.")
    suffix = PurePath(file_name).suffix.lower()
    if suffix == ".xls" and not data.startswith(_OLE2):
        raise Unreadable("This is not an Excel 97-2003 file. Save it again as .xlsx or .csv.")
    if suffix == ".xlsx":
        _check_xlsx(data)


def _check_xlsx(data):
    wrong = "This is not an .xlsx file, or it is damaged or locked with a password."
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if not data.startswith(b"PK") or "xl/workbook.xml" not in archive.namelist():
                raise Unreadable(wrong)
            for member in archive.infolist():
                # Count what it really unpacks to: the size a file declares can be a lie.
                member.file_size, member.CRC = MAX_UNZIPPED + 1, None
                with archive.open(member) as stream:
                    chunk = stream.read(1024 * 1024)
                    if member.filename.startswith("xl/worksheets/"):
                        _check_extent(chunk)
                    while chunk:
                        total += len(chunk)
                        if total > MAX_UNZIPPED:
                            raise Unreadable("The file unpacks to more than 100 MB.")
                        chunk = stream.read(1024 * 1024)
    except Unreadable:
        raise
    except Exception as error:  # zipfile raises many kinds for a damaged or locked file
        raise Unreadable(wrong) from error


def _spreadsheet(data, work):
    try:
        workbook = CalamineWorkbook.from_filelike(io.BytesIO(data))
        if len(workbook.sheet_names) > MAX_SHEETS:
            raise Unreadable(
                f"The workbook has more than {MAX_SHEETS} sheets. Copy the list into a new one."
            )
        return work(workbook)
    except (KeyboardInterrupt, SystemExit, MemoryError, Unreadable):
        raise
    except Exception as error:
        raise Unreadable("The file could not be read as a spreadsheet.") from error
    except BaseException as error:  # calamine panics: on a damaged file, or when memory runs out
        raise Unreadable(TOO_BIG) from error


@contextlib.contextmanager
def turn(wait=None):
    """One reading process at a time on this machine: each may take MEMORY_LIMIT of its 2 GB.

    A lock on a file among the uploads, which web and workers share. `wait` is how many seconds to
    wait before giving up with Busy; None waits until it is free.
    """
    from django.conf import settings  # the reading process itself runs without Django

    folder = Path(settings.MEDIA_ROOT)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / _LOCK).open("a") as lock:  # closing lets go, also when the process dies
        if wait is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            until = clock.monotonic() + wait
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if clock.monotonic() >= until:
                        raise Busy(
                            "The portal is reading another file just now. Try again in a moment."
                        ) from None
                    clock.sleep(0.1)
        yield


def _apart(action, data, file_name, *, wait=None, **options):
    """Do `action` in a process of its own, which cannot take more than MEMORY_LIMIT."""
    check_size(data, file_name)
    asked = {"action": action, "suffix": PurePath(file_name).suffix.lower(), **options}
    command = [sys.executable, "-m", __spec__.name, str(MEMORY_LIMIT)]
    with turn(wait):
        try:
            done = subprocess.run(  # noqa: S603 (nothing of the command comes from the file)
                command,
                input=json.dumps(asked).encode() + b"\n" + data,
                capture_output=True,
                cwd=_ROOT,
                timeout=TIME_LIMIT,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise Unreadable("Reading the file took too long.") from error
        # Below zero: ended by a signal, as when calamine cannot have the memory it asks for.
        if done.returncode < 0 or done.returncode == _OUT_OF_MEMORY:
            logger.warning("the reading process ended with status %s", done.returncode)
            raise Unreadable(TOO_BIG)
        if done.returncode:  # not the file's doing; its output may quote the file, so is not logged
            raise RuntimeError(f"the reading process ended with status {done.returncode}")
        answer = json.loads(done.stdout)
    if "unreadable" in answer:
        raise Unreadable(answer["unreadable"])
    return answer["result"]


def sheet_names(data, file_name):
    """For the web pages."""
    if file_name.lower().endswith(".csv"):
        return [""]
    return _apart("sheets", data, file_name, wait=WEB_WAIT)


def read(data, file_name, sheet=0):
    """The rows of one sheet, all the same width, without empty rows or columns at the end."""
    return _apart("rows", data, file_name, sheet=sheet)


def first(data, file_name):
    """(sheet, its rows) of the first sheet with something in it."""
    return _apart("first", data, file_name)


def look(data, file_name, sheet, header, rule_columns):
    """What the web pages show of a sheet (see _look): never its rows, which can be very large."""
    options = {"sheet": sheet, "header": header, "rule_columns": sorted(rule_columns)}
    return _apart("look", data, file_name, wait=WEB_WAIT, **options)


def split(rows, header):
    """(column names, which are never read, row numbers, rows) of what the heading row heads."""
    if header >= len(rows):
        raise Unreadable(f"The sheet has no row {header + 1}.")
    below = [(number, row) for number, row in enumerate(rows, 1) if number > header + 1]
    filled = [(number, row) for number, row in below if any(row)]
    numbers, kept = [number for number, _ in filled], [row for _, row in filled]
    return headings(rows[header]), mapping.locked_columns(rows, header), numbers, kept


# The reading process.


def _names(workbook):
    return [name[:100] for name in workbook.sheet_names]


def _sheet_names(data, suffix):
    return _spreadsheet(data, _names)


def _cell(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # a phone number typed into Excel is a number there
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    return str(value).replace("\0", "").strip()[:MAX_CELL]  # PostgreSQL stores no NUL


def _delimiter(text):
    """The one of , ; tab and bar under which most rows are as wide as the heading row.

    csv.Sniffer takes the comma of a title line such as "From 1 May, to 2 May" for the separator of
    a semicolon or tab file, and every row comes out wrong.
    """
    best, score = ",", (0, 0, 0)
    for delimiter in ",;\t|":
        try:
            reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
            rows = list(itertools.islice(reader, 200))
        except csv.Error:
            continue
        if not rows:
            break
        header = guess_header(rows)
        width = len(rows[header])
        alike = sum(len(row) == width for row in rows[header + 1 :])
        if width > 1 and (alike, -header, width) > score:
            best, score = delimiter, (alike, -header, width)
    return best


def _csv_rows(data):
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = "\0"
    if "\0" in text:  # also UTF-16, which cp1252 would "read"
        raise Unreadable("The file is not a UTF-8 or Windows text file.")
    rows, empty = [], 0
    try:
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text)):
            cells = [cell.strip()[:MAX_CELL] for cell in row]
            if any(cells):
                rows += [[]] * empty  # an empty row between filled ones keeps its place
                rows.append(cells)
                empty = 0
            else:
                empty += 1  # counted, not built: there may be millions at the end
    except csv.Error as error:
        raise Unreadable("The file could not be read as CSV.") from error
    return rows


def _sheet_rows(workbook, index):
    rows, text = [], 0
    for values in workbook.get_sheet_by_index(index).to_python(skip_empty_area=False):
        row = [_cell(value) for value in values]
        text += sum(map(len, row))
        if text > MAX_TEXT:  # a small file can repeat one long text a great many times
            raise Unreadable(
                "The sheet holds too much text to import. Delete the columns that are not needed, "
                "or split the list."
            )
        rows.append(row)
    return rows


def _tidy(rows):
    """Without empty rows and columns at the end, all the same width, within the limits."""
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((i + 1 for row in rows for i, cell in enumerate(row) if cell), default=0)
    if width > MAX_COLUMNS:
        raise Unreadable(f"The file has more than {MAX_COLUMNS} columns.")
    if filled_below(rows, guess_header(rows)) > MAX_ROWS:
        raise Unreadable(f"The file has more than {MAX_ROWS:,} rows.")
    return [row[:width] + [""] * (width - len(row)) for row in rows]


def _rows(data, suffix, sheet=0):
    if suffix == ".csv":
        return _tidy(_csv_rows(data))
    return _spreadsheet(data, lambda workbook: _tidy(_sheet_rows(workbook, sheet)))


def _first(data, suffix):
    def filled(workbook):
        for index in range(len(workbook.sheet_names)):
            if rows := _tidy(_sheet_rows(workbook, index)):
                return index, rows
        return None

    if suffix == ".csv":
        found = (0, rows) if (rows := _rows(data, suffix)) else None
    else:
        found = _spreadsheet(data, filled)
    if not found:
        raise Unreadable("The file is empty.")
    return found


def _look(data, suffix, sheet, header, rule_columns):
    """The sheets' names, and of the chosen one the headings, the number of rows below them, a few
    samples and a suggested target per column, and the values of the columns the rule may use.
    """
    if suffix == ".csv":
        sheets, rows = [""], _rows(data, suffix)
    else:
        sheets, rows = _spreadsheet(
            data,
            lambda workbook: (_names(workbook), _tidy(_sheet_rows(workbook, sheet))),
        )
    names, locked, _, rows = split(rows, header)
    samples, suggested, values = [], [], {}
    for index, name in enumerate(names):
        filled = (row[index] for row in rows if row[index])
        cells = [] if locked[index] else list(itertools.islice(filled, _SUGGEST_FROM))
        samples.append([cell[:SAMPLE] for cell in cells[: mapping.SAMPLES]])
        suggested.append(mapping.IGNORE if locked[index] else mapping.suggest(name, cells))
        if name.casefold() in rule_columns and not locked[index]:
            values[name.casefold()] = mapping.values_of(rows, index)
    return {
        "sheets": sheets,
        "names": names,
        "locked": locked,
        "count": len(rows),
        "samples": samples,
        "suggested": suggested,
        "values": values,
    }


def filled_below(rows, header):
    return sum(any(row) for row in rows[header + 1 :])


def guess_header(rows):
    """Of the first 20 rows, the one with the most column names we know or never read, if it has two
    or more; else the first with three or more cells of words.

    Taking a title or a group line for the headings would leave the private columns below unlocked.
    """
    top = rows[:HEADER_SEARCH]
    named = [(mapping.names_in(row), sum(map(bool, row)), -index) for index, row in enumerate(top)]
    if named:
        count, _, index = max(named)
        if count >= 2:
            return -index
    for index, row in enumerate(top):
        if sum(any(c.isalpha() for c in cell) for cell in row) >= 3:
            return index
    return 0


def _letter(index):
    """The spreadsheet's name for a column: A to Z, then AA."""
    name, number = "", index + 1
    while number:
        number, rest = divmod(number - 1, 26)
        name = chr(65 + rest) + name
    return name


def headings(row):
    """One name per column, all different: "Column C" for a blank one, "Phone (2)" for a repeat."""
    names, seen = [], set()
    for index, cell in enumerate(row):
        base = " ".join(cell.split())[:100] or f"Column {_letter(index)}"
        name, number = base, 1
        while name.casefold() in seen:
            number += 1
            name = f"{base} ({number})"
        seen.add(name.casefold())
        names.append(name)
    return names


def signature(names):
    """The same for the same headings in any order."""
    joined = "\n".join(sorted(name.casefold() for name in names))
    return hashlib.sha256(joined.encode()).hexdigest()


def _main(memory_limit):
    """The reading process: on stdin a line of JSON saying what is asked, then the file."""
    resource.setrlimit(resource.RLIMIT_AS, (int(memory_limit), int(memory_limit)))
    actions = {"sheets": _sheet_names, "rows": _rows, "first": _first, "look": _look}
    try:
        asked = json.loads(sys.stdin.buffer.readline())
        work = actions[asked.pop("action")]
        answer = {"result": work(sys.stdin.buffer.read(), **asked)}
        output = json.dumps(answer, ensure_ascii=False).encode("utf-8", "replace")
    except Unreadable as error:
        output = json.dumps({"unreadable": str(error)}).encode()
    except MemoryError:
        sys.exit(_OUT_OF_MEMORY)
    sys.stdout.buffer.write(output)


if __name__ == "__main__":
    _main(*sys.argv[1:])
