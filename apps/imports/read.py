"""Reading an uploaded spreadsheet (backend.md section 6, steps 1 to 3). No database here.

A sheet comes out as rows of text, one list per spreadsheet row, so row 1 is rows[0].
"""

import csv
import hashlib
import io
import itertools
import re
import zipfile
from datetime import date, datetime, time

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
_EXTENT = re.compile(rb'<(?:\w+:)?dimension ref="[A-Z]+\d+:([A-Z]+)(\d+)"')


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


def check_size(data):
    """The limits that hold before anything is read."""
    if len(data) > MAX_BYTES:
        raise Unreadable("The file is over 10 MB.")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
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
        raise Unreadable("The file is damaged or locked with a password.") from error


def _spreadsheet(data, work):
    try:
        return work(CalamineWorkbook.from_filelike(io.BytesIO(data)))
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as error:  # a damaged file can make calamine panic, not only raise
        raise Unreadable("The file could not be read as a spreadsheet.") from error


def sheet_names(data, file_name):
    if file_name.lower().endswith(".csv"):
        return [""]
    check_size(data)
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
    try:
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text))
        return [[cell.strip() for cell in row] for row in rows]
    except csv.Error as error:
        raise Unreadable("The file could not be read as CSV.") from error


def read(data, file_name, sheet=0):
    """The rows of one sheet, all the same width, without empty rows or columns at the end."""
    check_size(data)
    if file_name.lower().endswith(".csv"):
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
