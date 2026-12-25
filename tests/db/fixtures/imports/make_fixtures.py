"""Writes the import fixtures beside this file. Made-up data only, with Towbook-like columns.

The real Towbook export (errand X4) does not exist yet. The tests read the written files; run this
only to change them:

    cd tests/db/fixtures/imports
    uv run --no-project --with openpyxl --with xlwt python make_fixtures.py
"""

import csv
from datetime import date
from pathlib import Path

import openpyxl
import xlwt

HERE = Path(__file__).parent
TITLES = [["King Heavy Equipment - Call History"], ["Dates: 01/01/2026 to 06/30/2026"], []]
HEADERS = [
    "Call #",
    "Date",
    "Reason",
    "Bill To",
    "Contact Name",
    "Phone",
    "Alternate Phone",
    "Email",
    "Company",
    "Driver License #",
    "Plate",
    "VIN",
    "DOB",
    "Notes",
]
RENTAL, TOW, IMPOUND = "Equipment Rental", "Tow", "Impound"


def call(number, reason, name="", phone="", email="", *, bill_to="Cash", other="", company="",
         notes=""):  # fmt: skip
    private = [f"B{number}-555-00", f"FAKE{number}", f"1FAKEVIN{number:09d}", date(1980, 2, 3)]
    day = date(2026, 1, 1 + number % 28)
    return [
        number, day, reason, bill_to, name, phone, other, email, company, *private, notes,
    ]  # fmt: skip


# Spreadsheet rows 5 onwards. A whole number is stored as a number, as Excel does with one.
CALLS = [
    call(1001, RENTAL, "Marcus Bell", "(904) 555-0110", "marcus.bell@example.com",
         company="Bell Grading LLC", notes="317G for a week"),
    call(1002, TOW, "Tina Tow", "904-555-0111", bill_to="Motor club"),
    call(1003, RENTAL, "Dana Ortiz", 9045550112, "dana@example.com"),
    call(1004, RENTAL, "Marcus Bell", "904-555-0110"),
    call(1005, RENTAL, "Pat Existing", "(904) 555-0113", "pat@example.com"),
    call(1006, RENTAL, "Nobody Reachable", "555-12", "not-an-email"),
    call(1007, RENTAL, "Mixed Up", "904-555-0114", "other@example.com"),
    call(1008, RENTAL, "Rosa Diaz", "904-555-0115", "rosa@@example"),
    call(1009, RENTAL, "Sam Stop", "904-555-0116"),
    call(1010, RENTAL, "Robert Lee", "904-555-0117", "bob.lee@example.com"),
    call(1011, IMPOUND, "Owner Unknown", "904-555-0118", bill_to="Sheriff"),
    [],
    call(1012, RENTAL, "José Peña", "904-555-0119 / 904-555-0120", notes="Wants the 35P’s bucket"),
    call(1013, "", "No Reason", "904-555-0124"),
]  # fmt: skip

# A later export: other column order, the same calls again and two new renters.
NEWER = [
    *CALLS,
    call(1014, RENTAL, "Nina Newcomer", "904-555-0121", "nina@example.com"),
    call(1015, RENTAL, "O'Neil Ray", "904-555-0122"),
]
NEW_ORDER = [5, 7, 2, 4, 3, 0, 1, 6, 8, 13, 12, 11, 10, 9]


def text(value):
    return value.isoformat() if isinstance(value, date) else str(value)


def write_csv(name, rows, encoding):
    with (HERE / name).open("w", encoding=encoding, newline="") as file:
        csv.writer(file).writerows([[text(value) for value in row] for row in rows])


def write_xlsx(name, rows):
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row or [None])
    book.save(HERE / name)


def write_xls(name, rows):
    book = xlwt.Workbook()
    sheet = book.add_sheet("Calls")
    day = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            sheet.write(r, c, value, day) if isinstance(value, date) else sheet.write(r, c, value)
    book.save(str(HERE / name))


if __name__ == "__main__":
    first = [*TITLES, HEADERS, *CALLS]
    write_xlsx("calls.xlsx", first)
    write_xls("calls.xls", first)
    write_csv("calls_cp1252.csv", first, "cp1252")
    write_csv(
        "calls_newer.csv",
        [[row[i] for i in NEW_ORDER] for row in [HEADERS, *NEWER] if row],
        "cp1252",
    )
