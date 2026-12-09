"""Build CP01_OWNER_ACCEPTANCE_2_1_2.xlsx from the three acceptance CSVs (read-only inputs, same folder).

Usage: python owner_workbook.py   (run from docs/cp01/cp019)
"""
import csv
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

HERE = Path(__file__).resolve().parent
OUT = HERE / "CP01_OWNER_ACCEPTANCE_2_1_2.xlsx"
FONT = "Arial"
HEAD_FILL = PatternFill("solid", fgColor="1F3A5F")
INPUT_FILL = PatternFill("solid", fgColor="FFF2CC")   # cells the owner fills in
EXAMPLE_FILL = PatternFill("solid", fgColor="E7E6E6")
GOOD = PatternFill("solid", fgColor="D9EAD3")
BAD = PatternFill("solid", fgColor="F4CCCC")
GREY = PatternFill("solid", fgColor="EFEFEF")
THIN = Border(*(Side(style="thin", color="BFBFBF"),) * 4)
WRAP = Alignment(wrap_text=True, vertical="top")

REASON_UK = {
    "new automatic (2.0.3 abstained)": "Нове автоматичне (2.0.3 не визначала)",
    "confirmed by catalogue (VERIFIED)": "Підтверджено каталогом",
    "unchanged automatic": "Без змін з 2.0.3",
    "false confirmation of 2.1.2": "Відома помилка 2.1.2",
    "not automatic in 2.1.2": "2.1.2 не визначила",
}
OUTCOME_UK = {"correct": "збігається", "false": "НЕ збігається", "abstain": "не визначено"}
STATUS_UK = {"VERIFIED": "Підтверджено каталогом", "HIGH_CONFIDENCE": "Висока впевненість",
             "UNRESOLVED": "Не визначено", "CONFLICT": "Конфлікт"}
ROLE_UK = {"part": "деталь", "trim": "оздоблення", "assembly": "вузол"}


def rows(name):
    with open(HERE / name, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def strip_proposed(v):
    return (v or "").lstrip("∅")


def sheet(wb, title, headers, widths, data, inputs, choices):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c, w in zip(ws[1], widths):
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[c.column_letter].width = w
    ws.row_dimensions[1].height = 36
    for r in data:
        ws.append(r)
    n = ws.max_row
    for row in ws.iter_rows(min_row=2, max_row=n):
        for c in row:
            c.font = Font(name=FONT, size=10)
            c.alignment = WRAP
            c.border = THIN
    first_input = len(headers) - inputs + 1
    for col in range(first_input, len(headers) + 1):
        for r in range(2, n + 1):
            ws.cell(r, col).fill = INPUT_FILL
    letter = ws.cell(1, first_input).column_letter
    dv = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=True)
    dv.add(f"{letter}2:{letter}{n}")
    ws.add_data_validation(dv)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    return ws, letter, n


def main():
    wb = Workbook()
    guide = wb.active
    guide.title = "Як перевіряти"

    # 50 parts
    ctrl = rows("OWNER_CONTROL_50.csv")
    data = [[int(r["no"]), REASON_UK.get(r["sample_reason"], r["sample_reason"]), r["oem"], r["manufacturer"],
             r["seller_title"], r["category"], strip_proposed(r["previous_result_2_0_3"]) or "—",
             strip_proposed(r["new_result_2_1_2"]) or "—", STATUS_UK.get(r["new_status"], r["new_status"]),
             r["evidence"], strip_proposed(r["reference_label (Claude, for checking)"]),
             OUTCOME_UK.get(r["outcome_vs_reference"], r["outcome_vs_reference"]), None, None] for r in ctrl]
    ws50, v50, n50 = sheet(
        wb, "50 деталей",
        ["№", "Чому у вибірці", "OEM", "Марка", "Назва продавця", "Категорія", "Було (2.0.3)", "Стало (2.1.2)",
         "Статус 2.1.2", "Підстава рішення", "Очікуваний тип (розмітка Claude за назвою)", "2.1.2 vs розмітка",
         "ВАШЕ РІШЕННЯ", "Правильний тип / коментар"],
        [5, 22, 20, 10, 48, 16, 22, 22, 18, 30, 26, 14, 16, 34], data, 2,
        ["Правильно", "Неправильно", "Не впевнений"])
    ws50.conditional_formatting.add(f"L2:L{n50}", FormulaRule(formula=['$L2="збігається"'], fill=GOOD))
    ws50.conditional_formatting.add(f"L2:L{n50}", FormulaRule(formula=['$L2="НЕ збігається"'], fill=BAD))
    ws50.conditional_formatting.add(f"L2:L{n50}", FormulaRule(formula=['$L2="не визначено"'], fill=GREY))

    # 20 unidentified
    un = rows("UNIDENTIFIED_20.csv")
    data = [[int(r["no"]), r["oem"], r["seller_title"],
             "жодне правило не називає функцію" if r["why"].startswith("no rule") else
             "немає типу Master: " + r["why"].split(":", 1)[-1].strip(),
             strip_proposed(r["reference_label"]), None, None] for r in un]
    ws20, v20, n20 = sheet(
        wb, "20 невизначених",
        ["№", "OEM", "Назва продавця", "Чому не визначено", "Ймовірний тип (розмітка Claude)",
         "ВАШЕ РІШЕННЯ", "Правильний тип / коментар"],
        [5, 22, 60, 34, 30, 22, 34], data, 2,
        ["Тип вірний", "Інший тип", "Новий тип Master", "Не визначати"])

    # 87 proposed types
    pt = rows("PROPOSED_TYPES_TABLE.csv")
    pt.sort(key=lambda r: (r["category"], r["subcategory"], -int(r["offers_automatic"])))
    data = [[i, r["name_uk"], r["name_en"], r["category"], r["subcategory"], r["family"] or "—",
             ROLE_UK.get(r["role"], r["role"]), int(r["offers_automatic"]), int(r["distinct_oems"]),
             r["example_oems"], r["example_titles"].replace(" || ", "\n"), None, None]
            for i, r in enumerate(pt, 1)]
    ws87, v87, n87 = sheet(
        wb, "87 типів",
        ["№", "Назва (UA)", "Назва (EN)", "Категорія", "Підкатегорія", "Конструктивна родина", "Роль",
         "Пропозицій", "Різних OEM", "Приклади OEM", "Приклади назв продавців", "ВАШЕ РІШЕННЯ",
         "Нова назва / категорія / коментар"],
        [5, 28, 26, 16, 22, 18, 11, 11, 10, 30, 52, 16, 34], data, 2,
        ["Затвердити", "Змінити", "Відхилити"])
    for r in range(2, n87 + 1):
        ws87.cell(r, 8).number_format = "#,##0"

    # guide + summary (formulas count the owner's answers)
    g = guide
    g.column_dimensions["A"].width = 46
    g.column_dimensions["B"].width = 16
    g.column_dimensions["C"].width = 16
    g.column_dimensions["D"].width = 16
    g.column_dimensions["E"].width = 16
    lines = [
        ("CP-01 · Engine 2.1.2 — приймання власником", True),
        ("Тег cp01-recognition-engine-2.1.2 (a63b60b9). Holdout-5: точність 96,2% (302/314), повнота 85,1%, "
         "12 помилкових відповідностей.", False),
        ("", False),
        ("Що заповнювати: лише жовті стовпці «ВАШЕ РІШЕННЯ» (список) та «коментар» на трьох аркушах.", True),
        ("Усі інші стовпці — дані рушія, їх не змінюйте.", False),
        ("Стовпець «розмітка Claude» — орієнтир, а не істина: саме ваше рішення є остаточним.", False),
        ("Приклад заповнення: «50 деталей», рядок 1 — ВАШЕ РІШЕННЯ = Неправильно, коментар = "
         "«Скоба замка капота, не дверей».", False),
        ("", False),
    ]
    for text, bold in lines:
        g.append([text])
        g.cell(g.max_row, 1).font = Font(name=FONT, bold=bold, size=13 if g.max_row == 1 else 10)
        g.cell(g.max_row, 1).alignment = Alignment(wrap_text=False)
    head = g.max_row + 1
    g.append(["Аркуш", "Усього", "Перевірено", "Залишилось", ""])
    for c in g[head]:
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
    summary = [("50 деталей", v50, n50), ("20 невизначених", v20, n20), ("87 типів", v87, n87)]
    for name, col, n in summary:
        r = g.max_row + 1
        rng = f"'{name}'!${col}$2:${col}${n}"
        g.append([name, f"=ROWS({rng})", f"=COUNTA({rng})", f"=B{r}-C{r}"])
    g.append([])
    r0 = g.max_row + 1
    g.append(["Підсумок «50 деталей»", "Правильно", "Неправильно", "Не впевнений", "Точність за вами"])
    for c in g[r0]:
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
    rng = f"'50 деталей'!${v50}$2:${v50}${n50}"
    r = r0 + 1
    g.append(["Ваші відповіді", f'=COUNTIF({rng},"Правильно")', f'=COUNTIF({rng},"Неправильно")',
              f'=COUNTIF({rng},"Не впевнений")', f"=IF(B{r}+C{r}=0,\"—\",B{r}/(B{r}+C{r}))"])
    g.cell(r, 5).number_format = "0.0%"
    g.append([])
    r1 = g.max_row + 1
    g.append(["Підсумок «87 типів»", "Затвердити", "Змінити", "Відхилити", ""])
    for c in g[r1]:
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
    rng = f"'87 типів'!${v87}$2:${v87}${n87}"
    g.append(["Ваші відповіді", f'=COUNTIF({rng},"Затвердити")', f'=COUNTIF({rng},"Змінити")',
              f'=COUNTIF({rng},"Відхилити")', ""])
    for row in g.iter_rows(min_row=head, max_row=g.max_row):
        for c in row:
            if not c.font.bold:
                c.font = Font(name=FONT, size=10)
    g.append([])
    g.append(["Джерела: OWNER_CONTROL_50.csv, UNIDENTIFIED_20.csv, PROPOSED_TYPES_TABLE.csv (ця ж папка); "
              "у 50 деталях стовпець «Точність за вами» = Правильно / (Правильно + Неправильно)."])
    g.cell(g.max_row, 1).font = Font(name=FONT, size=9, italic=True)

    wb.save(OUT)
    print(OUT)


if __name__ == "__main__":
    main()
