# Styled Excel workbooks for the Export buttons: the current results, or an opportunity ranking.

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

INK, TEAL, ORANGE, MUTED = "252729", "217B72", "B35C00", "5B6064"
BAND = PatternFill("solid", fgColor="343739")
HEAD = PatternFill("solid", fgColor="E8F3F1")
SOFT = PatternFill("solid", fgColor="F5F5F5")
HIGHLIGHT = PatternFill("solid", fgColor="DDEFEC")
ESTIMATE = PatternFill("solid", fgColor="FFF1D6")
CONFIDENCE = {"High": ("E3F1EE", "1B5F57"), "Medium": ("FFF4DC", "7A4A00"), "Low": ("FDE9D9", "8A3B00")}
LINE = Border(bottom=Side(style="thin", color="DCDEDE"))
MONEY, TONS, PCT = '"$"#,##0', '#,##0" tons"', '0.0"%"'


def title(ws, text, subtitle, width):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=width)
    ws["A1"] = text
    ws["A1"].font = Font(size=16, bold=True, color="FFFFFF")
    ws["A1"].fill = BAND
    ws["A1"].alignment = Alignment(vertical="center", indent=1)
    ws.row_dimensions[1].height = 30
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=width)
    ws["A2"] = subtitle
    ws["A2"].font = Font(italic=True, color=MUTED)
    ws["A2"].alignment = Alignment(indent=1)
    return 4


def section(ws, row, text, width):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=width)
    cell = ws.cell(row, 1, text)
    cell.font = Font(size=12, bold=True, color=TEAL)
    cell.border = Border(bottom=Side(style="medium", color=TEAL))
    return row + 1


def table(ws, row, headers, rows, formats, highlight=None, confidence_col=None):
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row, c, h)
        cell.font = Font(bold=True, color=INK)
        cell.fill = HEAD
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="left" if c == 1 else "right")
    ws.row_dimensions[row].height = 32
    first = row + 1
    for i, values in enumerate(rows):
        r = first + i
        for c, v in enumerate(values, 1):
            cell = ws.cell(r, c, v)
            cell.border = LINE
            if formats[c - 1] and isinstance(v, (int, float)):
                cell.number_format = formats[c - 1]
            cell.alignment = Alignment(horizontal="left" if c == 1 else "right", wrap_text=c == 1)
            if highlight and highlight(i):
                cell.fill = HIGHLIGHT
                cell.font = Font(bold=True)
        if confidence_col:
            paint_confidence(ws.cell(r, confidence_col))
    return first + len(rows) + 1


def paint_confidence(cell):
    style = CONFIDENCE.get(str(cell.value))
    if style:
        cell.fill = PatternFill("solid", fgColor=style[0])
        cell.font = Font(bold=True, color=style[1])
        cell.alignment = Alignment(horizontal="center")


def widths(ws, values):
    for i, w in enumerate(values, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def scaled(v, k):
    return None if v is None else round(v * k)


def rounded(v, digits=0):
    return None if v is None else round(v, digits) if digits else round(v)


def analysis_workbook(d, period, summary):
    k = 3 if period == "quarter" else 1
    word = "quarter" if period == "quarter" else "month"
    s = (d.get("cts") or {}).get("summary") or {}
    who = (f"All customers ({d['customer_count']})" if d.get("all_customers")
           else "; ".join(d.get("customers") or []))
    wb = Workbook()

    ws = wb.active
    ws.title = "Summary"
    widths(ws, [34, 22, 30, 18])
    row = title(ws, "Inventory Decision Support Tool", f"{d['family']} · {who} · {d['start']} to {d['end']}", 4)
    if summary:
        row = section(ws, row, "Quick summary", 4)
        headline = summary.get("headline") or ""
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        ws.cell(row, 1, headline).font = Font(size=13, bold=True, color=INK)
        ws.cell(row, 1).alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = 36
        row += 1
        for text in summary.get("details") or []:
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
            ws.cell(row, 1, "• " + text).alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row].height = 15 * max(1, len(text) // 95 + 1)
            row += 1
        row += 1
    row = section(ws, row, "Key results", 4)
    savings = scaled(s.get("savings_month"), k)
    q = d.get("data_quality") or {}
    results = [
        ("Potential savings", savings, f"per {word}", MONEY),
        ("Recommended inventory", rounded(d.get("recommended")), "tons", TONS),
        ("Current inventory", rounded(d.get("inventory")), f"tons on {d.get('inventory_day') or ''}", TONS),
        ("Inventory difference", rounded(d.get("difference")), "tons", TONS),
        ("Current cost to serve", scaled(s.get("current_month"), k), f"per {word}", MONEY),
        ("Recommended cost to serve", scaled(s.get("recommended_month"), k), f"per {word}", MONEY),
        ("Average week", rounded((d.get("demand_stats") or {}).get("mean")), "tons", TONS),
        ("Standard deviation", rounded((d.get("demand_stats") or {}).get("sd")), "tons", TONS),
        ("Monthly demand", rounded(d.get("monthly_demand")), "tons", TONS),
        ("Inventory used per month", rounded(d.get("current_use"), 1), "of stock", PCT),
        ("Current stockout risk", rounded(d.get("current_risk"), 1), "", PCT),
        ("Selected stockout risk", d.get("risk"), "", PCT),
        ("Recommendation confidence", q.get("confidence"), f"{q.get('observations', '')} weeks of history", None),
        ("Cost confidence", s.get("confidence"),
         f"{round(100 * s['estimated_share'])}% of dollars estimated" if s.get("estimated_share") else "", None),
    ]
    for label, value, unit, fmt in results:
        ws.cell(row, 1, label).font = Font(bold=label == "Potential savings")
        cell = ws.cell(row, 2, value)
        if fmt and isinstance(value, (int, float)):
            cell.number_format = fmt
        cell.alignment = Alignment(horizontal="right")
        ws.cell(row, 3, unit).font = Font(color=MUTED)
        for c in (1, 2, 3):
            ws.cell(row, c).border = LINE
        if label == "Potential savings" and isinstance(value, (int, float)):
            cell.font = Font(size=14, bold=True, color=TEAL if value >= 0 else ORANGE)
            for c in (1, 2, 3):
                ws.cell(row, c).fill = HIGHLIGHT
        if "confidence" in label:
            paint_confidence(cell)
        row += 1
    row += 1
    row = section(ws, row, "Selection", 4)
    for label, value in (("Product family", d["family"]), ("Customers", who), ("SKUs", d.get("sku_count")),
                         ("Dates", f"{d['start']} to {d['end']}"), ("Stockout Risk", f"{d.get('risk')}%"),
                         ("Replenishment Frequency", f"{d.get('horizon')} week(s)"), ("Money shown per", word)):
        ws.cell(row, 1, label).font = Font(color=MUTED)
        ws.cell(row, 2, value).alignment = Alignment(horizontal="left")
        row += 1
    ws.sheet_view.showGridLines = False

    sc = wb.create_sheet("Scenarios")
    widths(sc, [34, 16, 14, 22, 20, 14, 20])
    row = title(sc, "Scenario Comparison", f"Money per {word}. The highlighted row is the selected Stockout Risk.", 7)
    rows = []
    for x in d.get("scenarios") or []:
        if x.get("tons") is None:
            rows.append([x["label"], None, None, None, None, None, x.get("reason")])
            continue
        rows.append([x["label"], rounded(x["tons"]), rounded(x.get("use")), scaled(x.get("carrying_month"), k),
                     scaled(x.get("cost_month"), k), rounded(x.get("risk"), 2), scaled(x.get("stockout_month"), k)])
    flags = [bool(x.get("recommended")) for x in d.get("scenarios") or []]
    table(sc, row, ["Scenario", "Inventory", "Used per month (%)", f"Holding + delayed cash per {word}",
                    f"Cost to serve per {word}", "Stockout risk (%)", f"Stockout loss per {word}"],
          rows, [None, TONS, '0"%"', MONEY, MONEY, '0.00"%"', MONEY], highlight=lambda i: flags[i])
    sc.sheet_view.showGridLines = False
    sc.freeze_panes = "B5"

    for name, key in (("Monthly", "months"), ("Quarterly", "quarters")):
        ws = wb.create_sheet(name)
        widths(ws, [14, 16, 15, 15, 15, 17, 15, 13, 60])
        row = title(ws, f"Cost to Serve by {name.lower()[:-2] if name == 'Monthly' else 'quarter'}",
                    "Estimated = dollars filled in for missing data (see 'What is estimated').", 9)
        periods = (d.get("cts") or {}).get(key) or []
        data = [[p["label"] + (" *" if p.get("partial") else ""), rounded(p.get("inventory_tons")),
                 rounded(p.get("holding")), rounded(p.get("delayed_cash")), rounded(p.get("freight")),
                 rounded(p.get("total")), rounded(p.get("estimated")), p.get("confidence"),
                 "; ".join(p.get("estimated_parts") or [])] for p in periods]
        end = table(ws, row, ["Period", "Avg inventory", "Holding", "Delayed cash", "Freight", "Cost to serve",
                              "Estimated", "Confidence", "What is estimated"], data,
                    [None, TONS, MONEY, MONEY, MONEY, MONEY, MONEY, None, None], confidence_col=8)
        for r in range(row + 1, end - 1):
            ws.cell(r, 6).font = Font(bold=True)
            if ws.cell(r, 7).value:
                ws.cell(r, 7).fill = ESTIMATE
            ws.cell(r, 9).alignment = Alignment(wrap_text=True, vertical="top")
        if periods:
            ws.cell(end, 1, "* Partial period: the selected dates cover only part of it.").font = Font(italic=True, color=MUTED)
            ws.auto_filter.ref = f"A{row}:I{end - 2}"
        ws.freeze_panes = f"B{row + 1}"
        ws.sheet_view.showGridLines = False

    notes = (d.get("cts") or {}).get("notes") or []
    ws = wb.create_sheet("Notes")
    widths(ws, [14, 110])
    row = title(ws, "Notes and estimates", "Where data was missing and how it was filled in.", 2)
    for n in notes:
        estimate = n.startswith("ESTIMATE:")
        tag = ws.cell(row, 1, "ESTIMATE" if estimate else "Note")
        tag.font = Font(bold=True, color="7A4A00" if estimate else MUTED)
        if estimate:
            tag.fill = ESTIMATE
        ws.cell(row, 2, n[9:].strip() if estimate else n).alignment = Alignment(wrap_text=True)
        row += 1
    ws.sheet_view.showGridLines = False
    return save(wb)


def ranking_workbook(family, rows, level, period, note, flags):
    k = 3 if period == "quarter" else 1
    word = "quarter" if period == "quarter" else "month"
    wb = Workbook()
    ws = wb.active
    ws.title = "Opportunities"
    widths(ws, [7, 46, 18, 16, 16, 20, 14, 12, 34])
    row = title(ws, f"Biggest opportunities · {family}", note or "", 9)
    data = []
    for i, r in enumerate(rows):
        name = r.get("label") or r.get("customer")
        data.append([i + 1, ("★ " if i < 5 and (r.get("savings_month") or 0) > 0 else "") + str(name),
                     rounded(r.get("inventory")), rounded(r.get("recommended")), rounded(r.get("difference")),
                     scaled(r.get("savings_month"), k), r.get("confidence"), r.get("observations"),
                     flags.get(r.get("customer") or "", "")])
    end = table(ws, row, ["#", level, "Current inventory", "Recommended", "Change", f"Savings per {word}",
                          "Confidence", "Weeks of history", "Low data"], data,
                [None, None, TONS, TONS, TONS, MONEY, None, "0", None],
                highlight=lambda i: i < 5 and (rows[i].get("savings_month") or 0) > 0, confidence_col=7)
    for r in range(row + 1, end - 1):
        cell = ws.cell(r, 6)
        if isinstance(cell.value, (int, float)):
            cell.font = Font(bold=True, color=TEAL if cell.value >= 0 else ORANGE)
    ws.freeze_panes = f"C{row + 1}"
    ws.auto_filter.ref = f"A{row}:I{max(row, end - 2)}"
    ws.sheet_view.showGridLines = False
    return save(wb)


def save(wb):
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
