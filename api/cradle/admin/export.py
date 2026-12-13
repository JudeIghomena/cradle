"""CSV downloads for netops (questions and the activity log).

Every cell is guarded against spreadsheet formula injection: a value starting with a tab or a carriage
return, or whose first character after any leading spaces, tabs, carriage returns and line feeds is
= + - @, is prefixed with a single quote, so a spreadsheet shows it as text instead of running it (some
spreadsheets trim leading whitespace before deciding a cell is a formula).
Questions, reasons and names are typed by people, so any of them could start with "=HYPERLINK(...)".
"""

import csv
import io
from collections.abc import Iterable, Sequence
from typing import Any

from fastapi import Response

EXPORT_MAX = 10_000
FORMULA_STARTS = ("=", "+", "-", "@")
CONTROL_STARTS = ("\t", "\r")
LEADING = " \t\r\n"


def guard(value: Any) -> str:
    text = "" if value is None else str(value)
    risky = text.startswith(CONTROL_STARTS) or text.lstrip(LEADING).startswith(FORMULA_STARTS)
    return "'" + text if risky else text


def csv_response(filename: str, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([guard(cell) for cell in header])
    for row in rows:
        writer.writerow([guard(cell) for cell in row])
    return Response(
        content=out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
