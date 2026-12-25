"""Reading an uploaded spreadsheet (backend.md section 6, steps 1 to 3). No database here.

A sheet comes out as rows of text, one list per spreadsheet row, so row 1 is rows[0].

A file is parsed in a process of its own with a hard memory limit, and this module is that process
too (see _apart). calamine takes memory for every cell from A1 to the last one used, and nothing in
a file has to say truthfully where that is.
"""

import csv
import hashlib
import io
import itertools
import json
import logging
import re
import resource
import subprocess
import sys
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
HEADER_SEARCH = 20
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


def _check_extent(start_of_sheet):
    """Refuse, before calamine allocates it, a sheet with something far below or beside its data."""
    if found := _EXTENT.search(start_of_sheet):
        column = 0
        for letter in found[1]:
            column = column * 26 + letter - ord("A") + 1
        if column * int(found[2]) > MAX_CELLS:
            last = (found[1] + found[2]).decode()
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
        return work(CalamineWorkbook.from_filelike(io.BytesIO(data)))
    except (KeyboardInterrupt, SystemExit, MemoryError):
        raise
    except Exception as error:
        raise Unreadable("The file could not be read as a spreadsheet.") from error
    except BaseException as error:  # calamine panics: on a damaged file, or when memory runs out
        raise Unreadable(TOO_BIG) from error


def _apart(action, data, file_name, sheet=0):
    """Do `action` in a process of its own, which cannot take more than MEMORY_LIMIT."""
    check_size(data, file_name)
    suffix = PurePath(file_name).suffix.lower()
    command = [sys.executable, "-m", __spec__.name, action, suffix, str(sheet), str(MEMORY_LIMIT)]
    try:
        done = subprocess.run(  # noqa: S603 (nothing of the command comes from the file)
            command, input=data, capture_output=True, cwd=_ROOT, timeout=TIME_LIMIT, check=False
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
    if file_name.lower().endswith(".csv"):
        return [""]
    return _apart("sheets", data, file_name)


def read(data, file_name, sheet=0):
    """The rows of one sheet, all the same width, without empty rows or columns at the end."""
    return _apart("rows", data, file_name, sheet)


def _sheet_names(data, suffix, sheet):
    return _spreadsheet(data, lambda workbook: workbook.sheet_names)


def _cell(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # a phone number typed into Excel is a number there
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    return str(value).replace("\0", "").strip()  # PostgreSQL stores no NUL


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
            cells = [cell.strip() for cell in row]
            if any(cells):
                rows += [[]] * empty  # an empty row between filled ones keeps its place
                rows.append(cells)
                empty = 0
            else:
                empty += 1  # counted, not built: there may be millions at the end
    except csv.Error as error:
        raise Unreadable("The file could not be read as CSV.") from error
    return rows


def _rows(data, suffix, sheet):
    if suffix == ".csv":
        rows = _csv_rows(data)
    else:
        rows = _spreadsheet(
            data,
            lambda workbook: [
                [_cell(value) for value in row]
                for row in workbook.get_sheet_by_index(sheet).to_python(skip_empty_area=False)
            ],
        )
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((i + 1 for row in rows for i, cell in enumerate(row) if cell), default=0)
    if width > MAX_COLUMNS:
        raise Unreadable(f"The file has more than {MAX_COLUMNS} columns.")
    if filled_below(rows, guess_header(rows)) > MAX_ROWS:
        raise Unreadable(f"The file has more than {MAX_ROWS:,} rows.")
    return [row[:width] + [""] * (width - len(row)) for row in rows]


def filled_below(rows, header):
    return sum(any(row) for row in rows[header + 1 :])


def guess_header(rows):
    """The first of 20 rows that looks like column names, else with three or more cells of words.

    Taking a wordy title line for the headings would leave the private columns below it unlocked.
    """
    top = rows[:HEADER_SEARCH]
    for index, row in enumerate(top):
        if mapping.looks_like_headings(row):
            return index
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


def _main(action, suffix, sheet, memory_limit):
    """The reading process: the file on stdin, the answer as JSON on stdout."""
    resource.setrlimit(resource.RLIMIT_AS, (int(memory_limit), int(memory_limit)))
    work = {"sheets": _sheet_names, "rows": _rows}[action]
    try:
        answer = {"result": work(sys.stdin.buffer.read(), suffix, int(sheet))}
        output = json.dumps(answer)
    except Unreadable as error:
        output = json.dumps({"unreadable": str(error)})
    except MemoryError:
        sys.exit(_OUT_OF_MEMORY)
    sys.stdout.write(output)


if __name__ == "__main__":
    _main(*sys.argv[1:])
