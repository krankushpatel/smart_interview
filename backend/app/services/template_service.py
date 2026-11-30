"""Generate and resolve downloadable Excel (.xlsx) bulk-import templates."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _build_workbook(headers: list[str], sample_rows: list[list[str]], out_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Template"

    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for row in sample_rows:
        ws.append(row)

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=12)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 16), 48)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)


def get_template_path(kind: Literal["students", "questions"]) -> Path:
    """Ensure the requested .xlsx template exists in app/templates/ and return its path."""
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    if kind == "students":
        path = TEMPLATES_DIR / "students_import_template.xlsx"
        if not path.exists():
            _build_workbook(
                headers=["name", "email"],
                sample_rows=[
                    ["Ram Sharma", "ram.sharma@example.com"],
                    ["Priya Verma", "priya.verma@example.com"],
                ],
                out_path=path,
            )
        return path

    path = TEMPLATES_DIR / "questions_import_template.xlsx"
    if not path.exists():
        _build_workbook(
            headers=["question", "category", "difficulty", "class_name", "keywords"],
            sample_rows=[
                [
                    "Explain the difference between a list and a tuple in Python.",
                    "Python",
                    "Easy",
                    "Computer Science",
                    "list, tuple, immutable, mutable",
                ],
                [
                    "How do database indexes improve SELECT query performance?",
                    "SQL",
                    "Medium",
                    "Database",
                    "B-tree, index, scan, latency",
                ],
            ],
            out_path=path,
        )
    return path
