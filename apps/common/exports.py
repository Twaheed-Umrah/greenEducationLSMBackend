"""CSV / XLSX / PDF exports. CSV cells are neutralised against spreadsheet formula injection."""
import csv
import io
import re

from django.http import HttpResponse

_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(v):
    if v is None:
        return ""
    if isinstance(v, str) and v.startswith(_DANGEROUS):
        return "'" + v
    return v


def to_csv(headers, rows) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for r in rows:
        w.writerow([safe_cell(c) for c in r])
    return buf.getvalue().encode("utf-8-sig")


def to_xlsx(headers, rows, title="Export") -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", " ", title).strip()[:31] or "Export"  # Excel forbids []:*?/\\ in sheet names and limits them to 31 chars
    ws.append(list(headers))
    for r in rows:
        ws.append([safe_cell(c) if isinstance(c, str) else (c if isinstance(c, (int, float)) else ("" if c is None else str(c))) for c in r])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_pdf(headers, rows, title="Export") -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), title=title)
    data = [list(headers)] + [[str("" if c is None else c)[:40] for c in r] for r in rows[:2000]]
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A8A")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 7),
                           ("GRID", (0, 0), (-1, -1), 0.25, colors.grey)]))
    doc.build([Paragraph(title, getSampleStyleSheet()["Title"]), Spacer(1, 8), t])
    return out.getvalue()


def build(fmt, headers, rows, title="Export"):
    rows = list(rows)
    if fmt == "xlsx":
        return to_xlsx(headers, rows, title), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
    if fmt == "pdf":
        return to_pdf(headers, rows, title), "application/pdf", "pdf"
    return to_csv(headers, rows), "text/csv; charset=utf-8", "csv"


def export_response(fmt, headers, rows, filename="export", title="Export"):
    body, ctype, ext = build(fmt, headers, rows, title)
    r = HttpResponse(body, content_type=ctype)
    r["Content-Disposition"] = f'attachment; filename="{filename}.{ext}"'
    r["Cache-Control"] = "private, no-store"
    return r
