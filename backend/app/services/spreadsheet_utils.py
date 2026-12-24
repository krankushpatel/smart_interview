"""Shared CSV and Excel (.xlsx) spreadsheet parser for student & question bulk imports."""
from __future__ import annotations

import csv
import io
import zipfile
import xml.etree.ElementTree as ET
from typing import Dict, List


ALLOWED_SPREADSHEET_EXTENSIONS = (".csv", ".xlsx")


def parse_xlsx_rows(raw_bytes: bytes) -> List[Dict[str, str]]:
    """Parse first worksheet of an .xlsx file into a list of lowercase-header dicts."""
    if not raw_bytes:
        raise ValueError("Uploaded .xlsx file is empty.")

    try:
        import openpyxl  # type: ignore
    except ImportError:
        openpyxl = None

    if openpyxl is not None:
        wb = None
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            ws = wb.active
            if ws is None:
                return []
            rows_iter = ws.iter_rows(values_only=True)
            headers = [str(c or "").strip().lower() for c in next(rows_iter, ())]
            out: List[Dict[str, str]] = []
            for row in rows_iter:
                out.append(
                    {
                        headers[i]: str(row[i] if i < len(row) and row[i] is not None else "").strip()
                        for i in range(len(headers))
                        if headers[i]
                    }
                )
            return out
        except Exception as exc:
            raise ValueError("Invalid or corrupted .xlsx file.") from exc
        finally:
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            shared: List[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root:
                    texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t")]
                    shared.append("".join(texts))

            sheet_name = next(
                (n for n in sorted(zf.namelist()) if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                None,
            )
            if not sheet_name:
                return []
            sroot = ET.fromstring(zf.read(sheet_name))
            raw_rows: List[List[str]] = []
            for row_el in sroot.iter():
                if not row_el.tag.endswith("}row"):
                    continue
                vals: List[str] = []
                for c_el in row_el:
                    if not c_el.tag.endswith("}c"):
                        continue
                    ctype = c_el.attrib.get("t", "")
                    val = ""
                    for child in c_el:
                        if child.tag.endswith("}v") and child.text is not None:
                            val = shared[int(child.text)] if ctype == "s" else child.text
                        elif child.tag.endswith("}is"):
                            val = "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t"))
                    vals.append(val.strip())
                if any(vals):
                    raw_rows.append(vals)
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError, OSError) as exc:
        raise ValueError("Invalid or corrupted .xlsx file.") from exc

    if not raw_rows:
        return []
    headers = [h.strip().lower() for h in raw_rows[0]]
    return [
        {headers[i]: (r[i] if i < len(r) else "").strip() for i in range(len(headers)) if headers[i]}
        for r in raw_rows[1:]
    ]


def parse_spreadsheet_rows(raw_bytes: bytes, filename: str) -> List[Dict[str, str]]:
    """Parse either .xlsx or .csv bytes into normalized lowercase-keyed dictionaries."""
    clean_name = (filename or "").strip().lower()
    if not any(clean_name.endswith(ext) for ext in ALLOWED_SPREADSHEET_EXTENSIONS):
        raise ValueError("Unsupported file type. Only .csv and .xlsx files are supported.")
    if not raw_bytes or not raw_bytes.strip():
        raise ValueError("Uploaded file is empty.")
    if clean_name.endswith(".xlsx"):
        return parse_xlsx_rows(raw_bytes)
    text = raw_bytes.decode("utf-8-sig", errors="ignore")
    reader = csv.DictReader(io.StringIO(text))
    return [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items()} for r in reader]
