"""Whole sheets: which delimiter, which row is taken for the headings, which columns are never read.

Every layout of the reviews of the import, and towing and rental exports like them. Made-up
data only. Nothing here needs a database or a reading process.
"""

import csv
import io
import random

import pytest

from apps.imports import mapping, read

COMMA, ALL = ",", ",;\t|"


def lines(text):
    """One row per line, cells apart by "~" so that a cell can hold a comma or a bar."""
    return [line.split("~") for line in text.strip("\n").split("\n")]


def load(rows, delimiter):
    """The rows as the portal reads them from a CSV file, and the delimiter it took."""
    buffer = io.StringIO()
    csv.writer(buffer, delimiter=delimiter).writerows(rows)
    data = buffer.getvalue()
    return read._rows(data.encode(), ".csv"), read._delimiter(data)


def never_read(rows, header):
    """The positions of the columns that are never read with the heading row at rows[header]."""
    return {index for index, locked in enumerate(read.split(rows, header)[1]) if locked}


NAMED = ["Name", "Phone", "Driver License #", "DOB"]
PERSON = ["Ann Lee", "904-555-0100", "B1001-555-00", "1980-02-03"]
PRIVATE = ["Driver License #", "DOB"]


def above(*over):
    return [*over, NAMED, PERSON, PERSON]


ANN = ["Ann Lee", "(904) 555-0111", "1 Main St, Jax, FL", "Trencher", "Cash", "Cash"]
WALK = ["Walk-in", "", "2 Oak St, Jax, FL", "Plate Compactor", "Credit Card", "Gift Card"]
STORE = ["Customer Name", "Phone", "Address", "Equipment", "Payment Type", "Deposit Type"]


PEOPLE_ROWS = [
    ["R-101", "Ann Lee", "(904) 555-0111", "X000-111-22-333", "4/5/1980"],
    ["R-102", "Bo Park", "(904) 555-0112", "X000-444-55-666", "6/7/1975"],
]


def two_lines(upper, lower):
    """Headings written over two lines, over two people."""
    return [upper.split("~"), lower.split("~"), *PEOPLE_ROWS]


def under_letterhead(headings, *over, office="King Heavy Equipment~123 Main St~(904) 555-0100"):
    """A list under the office's address line, which fills as many cells as the list is wide."""
    return [
        *over,
        office.split("~"),
        [],
        headings.split("~"),
        ["Ann Lee", "(904) 555-0111", "4242"],
        ["Bo Park", "(904) 555-0112", "1111"],
    ]


def walk_in(at, people=30):
    """A customer list with one person without a phone on spreadsheet row `at`."""
    rows = [STORE] + [ANN] * people
    rows.insert(at - 1, WALK)
    return rows


def letterhead(phone):
    return [
        ["King Heavy Equipment", "Lic # CGC0000"],
        ["Customer List", "2026"],
        [],
        ["Customer Name", phone, "City"],
        ["Ann Lee", "904-555-0111", "Jax"],
        ["Bo Park", "904-555-0112", "Jax"],
    ]


# (id, delimiters, spreadsheet row of the headings, headings of the never-read columns, the sheet)
SHEETS = [
    # First review: a wordy title above the headings (D-086), and the Towbook-like fixture.
    ("plain", ALL, 1, PRIVATE, above()),
    ("wordy title", ALL, 2, PRIVATE, above(["Call Report", "From January", "To February"])),
    ("call history", ALL, 4, ["Driver License #", "Plate", "VIN", "DOB"], lines("""
King Heavy Equipment - Call History
Dates: 01/01/2026 to 06/30/2026

Call #~Date~Reason~Bill To~Contact Name~Phone~Email~Company~Driver License #~Plate~VIN~DOB~Notes
1001~2026-01-22~Equipment Rental~Cash~Marcus Bell~(904) 555-0110~~Bell LLC~B1~FAKE1~1FAKE1~1980~x
""")),
    ("commas in the titles", ALL, 4, [], lines("""
King Heavy, Jacksonville, FL
From 1 May, to 2 May

Name~Phone~Email~Notes
Lee, Ann~904-555-0100~a@example.com~a; b; c; d; e
Lee, Bo~904-555-0100~a@example.com~a; b; c; d; e
""")),
    # Second review: lines above the headings (D-089).
    ("group line", COMMA, 2, PRIVATE, above(["Customer", "", "Contact", ""])),
    ("group line naming a private one", COMMA, 2, PRIVATE,
     above(["Customer", "", "Driver License", ""])),
    ("vin inside a word", COMMA, 2, PRIVATE, above(["Moving & Recovery", "Serving Jacksonville"])),
    ("card and plate in the title", COMMA, 2, PRIVATE,
     above(["Payment Card Report", "Plate Summary"])),
    ("headings of two lines, private words above", ALL, 2, ["Number", "Date"], [
        ["", "", "Driver License", "Date of Birth"], ["Name", "Phone", "Number", "Date"], PERSON,
    ]),
    ("headings of two lines, private words under", ALL, 1, ["Driver", "Date of"], [
        ["Name", "Phone", "Driver", "Date of"], ["", "", "License", "Birth"], PERSON,
    ]),
    ("headings of two lines, both filled", COMMA, 1, ["Driver", "Date"], [
        ["Customer", "Phone", "Driver", "Date"], ["Name", "Number", "License", "of Birth"], PERSON,
    ]),
    # A name or phone column written over two lines as well.
    ("two lines, a name column too", ALL, 1, ["Driver", "Date of"], two_lines(
        "Contract~Customer~Phone~Driver~Date of", "~Name~~License~Birth")),
    ("two lines, contact over name", ALL, 1, ["Driver", "Date of"], two_lines(
        "Contract~Contact~Phone~Driver~Date of", "Number~Name~~License~Birth")),
    ("two lines, a phone column too", ALL, 1, ["Driver", "Date of"], two_lines(
        "Contract~Customer Name~Phone~Driver~Date of", "~~Number~License~Birth")),
    ("two lines, name, vehicle and state", ALL, 1, ["Vehicle", "DL"], two_lines(
        "Contract~Customer~Phone~Vehicle~DL", "~Name~~Plate~State")),
    ("two lines, type and address under usual names", ALL, 1, ["Driver"], two_lines(
        "Contract~Customer~Phone~Driver~E-mail", "~Type~No.~License~Address")),
    ("card in the data", COMMA, 2, [], lines("""
Card payments
Name~Phone~Reason~Notes
Kevin Ray~~Card on file~paid by card
""")),
    # Third review: a row of data taken for the headings.
    ("walk-in on row 3", ALL, 1, [], walk_in(3)),
    ("walk-in on row 2", ALL, 1, [], walk_in(2)),
    ("walk-in on row 11", ALL, 1, [], walk_in(11)),
    ("walk-in on row 20", ALL, 1, [], walk_in(20)),
    ("walk-in last of a short list", ALL, 1, [], walk_in(8, people=6)),
    ("walk-in, no commas in the file", ";", 1, [],
     [[cell.replace(",", "") for cell in row] for row in walk_in(8, people=6)]),
    ("rental contracts", ALL, 1, [], lines("""
Contract~Customer Name~Phone~Equipment~Payment Type~Deposit Type~Total
R-101~Ann Lee~(904) 555-0111~Trencher~Cash~Cash~90
R-102~Bo Park~(904) 555-0112~Auger~Cash~Cash~50
R-103~Walk-in~~Plate Compactor~Credit Card~Gift Card~65
R-104~Cy Diaz~(904) 555-0113~Lift~Cash~Cash~1
""")),
    ("phone type cell", COMMA, 1, [], lines("""
Name~Phone~Phone Type~Item~Paid By
Ann Lee~(904) 555-0100~Cell~Trencher~Cash
Walk In~~Cell~Plate compactor~Credit card
Bo Park~(904) 555-0101~Cell~x~y
""")),
    ("company as customer type", COMMA, 1, [], lines("""
Full Name~Cell Phone~Customer Type~Item Rented~Payment
Ann Lee~(904) 555-0100~Individual~Trencher~Cash
Lee Roofing~~Company~Plate compactor~Visa card
""")),
    # Third review: the line under the headings.
    ("first row is a company without a phone", ALL, 1, [], lines("""
Customer Name~Customer Type~Phone~Email~Equipment~Deposit Method
Lee Roofing~Company~~~Plate Compactor~Card
Bo Park~Individual~(904) 555-0100~~Trencher~Cash
""")),
    ("first row is a business without a phone", COMMA, 1, [], lines("""
Customer Name~Customer Type~Phone~Email~Equipment~Deposit Method
Lee Roofing~Business~~~Plate Compactor~Card
""")),
    ("first row has no phone", COMMA, 1, [], lines("""
Name~Phone~Phone Type~Description~Payment
Ann Lee~~Cell~14in plate compactor~Gift card
""")),
    ("renter headings, first row has no phone", COMMA, 1, [], lines("""
Contract~Renter~Renter Tel.~Item Rented~Out~Due~Rate
R1~Ann Lee~~Plate Compactor~1/2~1/3~65
R2~Bo Park~(904) 555-0100~Trencher~1/2~1/3~90
""")),
    # Third review: a private word above an ordinary heading.
    *[
        (f"letterhead over {phone!r}", COMMA, 4, [], letterhead(phone))
        for phone in (
            "Mobile Phone", "Primary Phone", "Customer Phone", "Phone 1", "Telephone",
            "Renter Phone", "Cust. Ph", "Contact Number",
        )
    ],
    ("licensed to", COMMA, 3, [], lines("""
Licensed to:~King Heavy

Renter Name~Mobile Phone~Email Address
Ann Lee~(904) 555-0100~a@example.com
""")),
    ("licensed to, right above", COMMA, 2, [], lines("""
Report~Licensed to King Heavy
Renter Name~Renter Phone~E-Mail~Start
Ann Lee~(904) 555-0100~a@example.com~1/2
""")),
    ("report filter: cards", COMMA, 4, [], lines("""
Customer report
Payment filter~Credit cards and cash

Renter~Mobile Phone~Customer Email
Ann Lee~(904) 555-0100~a@example.com
""")),
    ("report filter: plate compactor", COMMA, 4, [], lines("""
Item~Plate compactor
Period~2026

Renter~Mobile Phone~Customer Email
Ann Lee~(904) 555-0100~a@example.com
""")),
    ("filter lines", COMMA, 5, [], lines("""
Rental report~
Payment:~Credit Card
Item:~Plate compactor

Name~Phone~Email~Start~End
Ann Lee~(904) 555-0100~a@example.com~1/2~1/3
""")),
    ("account block", COMMA, 2, [], lines("""
Account:~Visa card ending 1111
Name~Phone Number~Account Email~Tags
Ann Lee~(904) 555-0100~a@example.com~vip
""")),
    ("group line naming the plate", COMMA, 2, ["Year"], lines("""
Customer~~~Vehicle / Plate~~
Name~Phone~Email~Year~Make~Color
Ann Lee~(904) 555-0100~a@example.com~2019~Ford~Red
""")),
    # Towing and equipment rental exports.
    ("towing calls", ALL, 4, ["Plate", "VIN"], lines("""
King Heavy Towing
Calls 01/01/2026 - 01/31/2026

Call #~Date~Reason~Account~Contact Name~Contact Phone~Email~Make~Plate~State~VIN~Driver~Payment Type~Notes
1001~01/02/2026~Tow~Cash~Ann Lee~(904) 555-0100~~Ford~ABC123~FL~1FTFAKE~Bo~Credit Card~gate code 12
""")),  # noqa: E501
    ("dispatch log under the office number", ALL, 3, ["Plate #"], lines("""
King Heavy Towing~(904) 555-0100
Dispatch log
Call #~Customer~Phone~Pickup Location~Destination~Tow Reason~Plate #
7~Ann Lee~(904) 555-0101~12 Main St~Yard~Flat tire~FAKE1
""")),
    ("impound lot", ALL, 1, ["VIN #", "Plate #", "Plate State"], lines("""
Stock #~Year~Make~Model~VIN #~Plate #~Plate State~Owner Name~Owner Phone~Lien Holder
S1~2019~Ford~F-150~1FAKE~FAKE1~FL~Ann Lee~(904) 555-0100~Company
""")),
    ("rental customers", ALL, 1, ["Card on File", "Driver's License", "Date of Birth"], lines("""
Customer #~Customer Name~Company~Billing Address~City~State~Zip~Phone~Mobile Phone~Email~Tax Exempt~Credit Limit~Card on File~Driver's License~Date of Birth~Last Rental~Notes
C1~Ann Lee~Lee Roofing~1 A St~Irvine~FL~32205~(904) 555-0100~~a@example.com~N~500~Visa 1111~L123~01/01/1980~2026-01-01~
""")),  # noqa: E501
    ("counter system customers", ALL, 1, ["Drivers License", "DL State", "DOB"], lines("""
Customer Number~Last Name~First Name~Address~Home Phone~Work Phone~Mobile~E-Mail~Drivers License~DL State~DOB~Price Level
14~Lee~Ann~1 A St~~~(904) 555-0100~a@example.com~L123~FL~1/1/1980~Gift Card
""")),  # noqa: E501
    ("rental transactions", ALL, 4, ["Credit Card #"], lines("""
Rental Transactions
Printed 12/01/2026~Page 1

Contract #~Status~Date Out~Customer~Mobile Phone~Item~Qty~Deposit Method~Credit Card #~Total
501~Open~12/01/2026~Company~~Plate Compactor~1~Gift Card~x1111~65.00
502~Closed~12/01/2026~Ann Lee~(904) 555-0100~Moving pads~6~Cash~~12.00
""")),
    ("quickbooks contacts", COMMA, 3, [], lines("""
Customer Contact List~~~~~~

~Customer~Bill To~Primary Contact~Main Phone~Fax~Balance Total
~Ann Lee~x~Ann~(904) 555-0100~~0
""")),
    ("two columns", COMMA, 1, [], lines("""
Name~Phone
Lee Roofing~
Bo Park~(904) 555-0100
""")),
    # A letterhead of three or more cells with a phone, over a list no wider than it.
    ("letterhead as wide as the list", ALL, 3, [],
     under_letterhead("Customer Name~Phone~Email")),
    ("letterhead over a card column", ALL, 3, ["Card Last 4"],
     under_letterhead("Customer Name~Phone~Card Last 4")),
    ("letterhead over a numbered phone", ALL, 3, ["DOB"],
     under_letterhead("Customer Name~Phone 1~DOB")),
    ("letterhead of phone and email", ALL, 3, ["Driver License #"],
     under_letterhead("Customer Name~Phone~Driver License #",
                      office="Phone:~(904) 555-0100~Email:~office@example.com")),
    ("letterhead under a wordy title", ALL, 4, ["DOB"],
     under_letterhead("Customer Name~Phone~DOB", ["Call Report", "From May", "To June"])),
    # Choosing the letterhead by hand must not open what is closed under the real headings.
    ("letterhead of usual words over two lines", ALL, 4, ["Number", "Date"], [
        ["Phone:", "(904) 555-0100", "Email:", "office@example.com"],
        [],
        ["Driver License", "", "Date of Birth", ""],
        ["Number", "Name", "Date", "Phone"],
        ["B1-555", "Ann Lee", "1980-02-03", "(904) 555-0111"],
        ["B1-556", "Bo Park", "1980-02-04", "(904) 555-0112"],
    ]),
    # A heading row the portal knows no name of, under two titles: still the headings, not a title.
    ("unknown headings under titles", COMMA, 3, ["Driver Lic", "DOB"], lines("""
Call Report~From January~To February~For~Page
Printed By~The Front Desk~At The Office~On~Friday
Who~Ring~Driver Lic~DOB
Ann Lee~904-555-0100~B1~1980
""")),
]  # fmt: skip


@pytest.mark.parametrize(
    ("delimiters", "row", "private", "sheet"),
    [case[1:] for case in SHEETS],
    ids=[case[0] for case in SHEETS],
)
def test_a_sheet(delimiters, row, private, sheet):
    for delimiter in delimiters:
        rows, taken = load(sheet, delimiter)
        assert taken == delimiter
        assert read.guess_header(rows) + 1 == row, f"heading row, {delimiter!r}"
        names = read.headings(rows[row - 1])
        closed = never_read(rows, row - 1)
        assert [names[index] for index in sorted(closed)] == private, f"never read, {delimiter!r}"
        # Whatever other row somebody chooses, the same columns stay closed.
        for other in range(min(len(rows), read.HEADER_SEARCH)):
            assert closed <= never_read(rows, other), f"row {other + 1} chosen, {delimiter!r}"


# Generated sheets: the heading row and the private columns are known because they were put there.

NAME_HEADINGS = [
    "Name", "Full Name", "Customer Name", "Contact Name", "Renter Name", "Renter", "Customer",
    "Contact",
]  # fmt: skip
PHONE_HEADINGS = [
    "Phone", "Phone Number", "Mobile", "Mobile Phone", "Primary Phone", "Customer Phone",
    "Renter Tel.", "Cust. Ph", "Cell #", "Telephone", "Contact Number", "Home Phone",
]  # fmt: skip
EMAIL_HEADINGS = ["Email", "E-mail", "Email Address", "Customer Email"]
PEOPLE = ["Ann Lee", "Bo Park", "Walk-in", "Lee Roofing", "Company"]
ITEMS = ["Plate Compactor", "Trencher", "Moving pads", "14in plate compactor", "Auger"]
PAID = ["Gift Card", "Credit Card", "Cash", "Card on file", "Visa card"]
OTHER_COLUMNS = {
    "Company": ["Lee Roofing", "", "Company"],
    "Customer Type": ["Company", "Individual", "Business"],
    "Address": ["1 Main St, Jax, FL", "2 Oak St, Jax, FL"],
    "City": ["Irvine", "Jax"],
    "Equipment": ITEMS,
    "Item Rented": ITEMS,
    "Payment Type": PAID,
    "Deposit Method": PAID,
    "Notes": ["paid by card", "call cell first", "", "licensed contractor"],
    "Reason": ["Equipment Rental", "Tow"],
    "Phone Type": ["Cell", "Home", "Mobile"],
    "Preferred Contact": ["Phone", "Email", "Text"],
    "Call #": ["1001", "1002"],
    "Date Out": ["12/01/2026"],
    "Total": ["65.00", ""],
}
PRIVATE_COLUMNS = {
    "Driver License #": "B123-555-00",
    "Driver's License": "L123",
    "Licence No": "L77",
    "DL #": "D-9",
    "DOB": "1980-02-03",
    "Date of Birth": "02/03/1980",
    "SSN": "900-00-0000",
    "Social Security": "900-00-0001",
    "Plate": "FAKE1",
    "License Plate": "FAKE2",
    "VIN": "1FAKEVIN000000001",
    "Credit Card": "Visa 1111",
    "Card on File": "x1111",
}
# Headings written over two lines: (upper, lower, value).
SPLIT_ABOVE = [("Driver License", "Number", "B1-555"), ("Date of Birth", "Date", "1980-02-03")]
SPLIT_UNDER = [("Driver", "License", "B1-555"), ("Date of", "Birth", "1980-02-03")]
# A name, phone or email heading written over two lines: the first word stays in the heading row.
WRAPPED = {
    name: tuple(name.split(" ", 1))
    for name in (*NAME_HEADINGS, *PHONE_HEADINGS, *EMAIL_HEADINGS, "Customer Type")
    if name.startswith(("Customer ", "Contact ", "Renter ", "Phone ", "Mobile ", "Email "))
    and name != "Renter Tel."  # "Tel." is not a word that is known to finish a heading
}
TITLES = [
    ["King Heavy Equipment - Call History"],
    ["Dates: 01/01/2026 to 06/30/2026"],
    ["Call Report", "From January", "To February"],
    ["King Heavy Equipment", "Lic # CGC0000"],
    ["Licensed to:", "King Heavy"],
    ["Item", "Plate compactor"],
    ["Payment:", "Credit Card"],
    ["Moving & Recovery", "Serving Jacksonville"],
    ["King Heavy Towing", "(904) 555-0100"],
    ["King Heavy Equipment", "123 Main St", "(904) 555-0100"],
    ["Phone:", "(904) 555-0100", "Email:", "office@example.com"],
]


def generate(seed):
    """(sheet, spreadsheet row of the headings, positions of the private columns, delimiter)."""
    pick = random.Random(seed)  # noqa: S311 (test data)
    columns = [(pick.choice(NAME_HEADINGS), PEOPLE), (pick.choice(PHONE_HEADINGS), "phone")]
    if pick.random() < 0.5:
        columns.append((pick.choice(EMAIL_HEADINGS), "email"))
    columns += [
        (name, OTHER_COLUMNS[name]) for name in pick.sample(list(OTHER_COLUMNS), pick.randint(0, 6))
    ]
    hidden = pick.sample(list(PRIVATE_COLUMNS), pick.randint(0, 4))
    columns += [(name, [PRIVATE_COLUMNS[name]]) for name in hidden]
    kind = pick.choice(["one line", "one line", "split above", "split under"])
    split = {"split above": SPLIT_ABOVE, "split under": SPLIT_UNDER}.get(kind, [])
    for upper, lower, value in split:
        heading = lower if kind == "split above" else upper
        columns.append((heading, [value]))
    order = list(range(len(columns)))
    if pick.random() < 0.6:
        pick.shuffle(order)
    columns = [columns[i] for i in order]
    headings = [name for name, _ in columns]
    private = {
        index
        for index, name in enumerate(headings)
        if name in hidden or name in [s[1 if kind == "split above" else 0] for s in split]
    }

    top = []
    for title in pick.sample(TITLES, pick.randint(0, 3)):
        top.append(title)
        # Right over the headings only where both columns under it are a name or a phone.
        if not (order[:2] in ([0, 1], [1, 0]) and pick.random() < 0.3):
            top.append([])
    if kind == "split above":
        words = {lower: upper for upper, lower, _ in split}
        top.append([words.get(name, "") for name in headings])
    block = [*top, headings]
    if kind == "split under":
        words = {upper: lower for upper, lower, _ in split}
        under = [words.get(name, "") for name in headings]
        for index, name in enumerate(headings):
            if name in WRAPPED and pick.random() < 0.5:
                headings[index], under[index] = WRAPPED[name]
        block.append(under)

    def cell(values, number):
        if values == "phone":
            return "" if pick.random() < 0.25 else f"(904) 555-01{number % 100:02}"
        if values == "email":
            return "" if pick.random() < 0.5 else f"p{number}@example.com"
        return pick.choice(values)

    data = [[cell(values, n) for _, values in columns] for n in range(pick.randint(3, 30))]
    delimiter = pick.choice(ALL)
    return [*block, *data], len(top) + 1, private, delimiter


@pytest.mark.parametrize("seed", range(400))
def test_a_generated_sheet(seed):
    sheet, row, private, delimiter = generate(seed)
    rows, taken = load(sheet, delimiter)
    shown = "\n".join("~".join(line) for line in sheet[: row + 3])
    assert taken == delimiter, shown
    assert read.guess_header(rows) + 1 == row, shown
    assert never_read(rows, row - 1) == private, shown
    for other in range(min(len(rows), read.HEADER_SEARCH)):
        assert private <= never_read(rows, other), f"row {other + 1} chosen\n{shown}"


def test_the_sheets_that_are_generated_are_of_every_kind():
    """A generator that stops producing a case would pass without testing it."""
    made = [generate(seed) for seed in range(400)]
    assert {delimiter for *_, delimiter in made} == set(ALL)
    assert sum(row > 1 for _, row, _, _ in made) > 100  # something above the headings
    assert sum(bool(private) for _, _, private, _ in made) > 200
    walk_ins = sum("" == sheet[row][sheet[row - 1].index(phone)]
                   for sheet, row, _, _ in made
                   for phone in PHONE_HEADINGS if phone in sheet[row - 1])  # fmt: skip
    assert walk_ins > 40  # the first row under the headings has no phone
    wrapped = {second for _, second in WRAPPED.values()}
    assert sum(bool(wrapped & set(sheet[row])) for sheet, row, _, _ in made) > 30  # two lines


def test_the_row_under_the_headings_is_the_second_line_only_without_digits_and_values():
    headings = ["Name", "Phone", "Driver", "Date of"]
    assert mapping.locked_columns([headings, ["", "", "License", "Birth"]], 0) == [0, 0, 1, 1]
    assert mapping.locked_columns([headings, ["Walk-in", "", "Card", ""]], 0) == [0, 0, 0, 0]
    assert mapping.locked_columns([headings, ["", "", "Card 2", ""]], 0) == [0, 0, 0, 0]
    assert mapping.locked_columns([headings, ["Name", "No.", "License", ""]], 0) == [0, 0, 1, 0]
    assert mapping.locked_columns([headings, ["E-mail", "", "License", ""]], 0) == [0, 0, 1, 0]
    assert mapping.locked_columns([headings, ["", "Cell", "Card", ""]], 0) == [0, 0, 0, 0]


@pytest.mark.parametrize(
    "heading", ["Social\nSecurity #", "Social\r\nSecurity", "Social  Security"]
)
def test_a_private_heading_wrapped_inside_its_cell_is_closed(heading):
    rows = [["Customer Name", "Phone", heading], ["Ann Lee", "(904) 555-0111", "000-00-1234"]]
    assert mapping.locked_columns(rows, 0) == [0, 0, 1]
    assert mapping.suggest(heading, ["000-00-1234"]) == mapping.IGNORE
