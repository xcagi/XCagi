"""Synthetic OOXML workbooks for drawing and range review tests."""

from io import BytesIO
from zipfile import ZipFile


def package(*, objects=None, drawing_rels=None):
    marker = "<x:from><x:col>0</x:col><x:colOff>1</x:colOff><x:row>0</x:row><x:rowOff>2</x:rowOff></x:from>"
    shape = '<x:sp><x:nvSpPr><x:cNvPr id="1" name="shape"/><x:cNvSpPr/></x:nvSpPr><x:spPr/><x:txBody><a:bodyPr vertOverflow="clip" horzOverflow="clip"/><a:p><a:r><a:t>标题</a:t></a:r></a:p></x:txBody></x:sp>'
    if objects is None:
        objects = f'<x:oneCellAnchor>{marker}<x:ext cx="100" cy="200"/>{shape}<x:clientData/></x:oneCellAnchor>'
    files = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/xl/drawings/drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/></Types>',
        "xl/workbook.xml": '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="表" r:id="r1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><drawing r:id="r2"/></worksheet>',
        "xl/worksheets/_rels/sheet1.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/></Relationships>',
        "xl/drawings/drawing1.xml": f'<x:wsDr xmlns:x="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">{objects}</x:wsDr>',
    }
    if drawing_rels is not None:
        files["xl/drawings/_rels/drawing1.xml.rels"] = drawing_rels
    output = BytesIO()
    with ZipFile(output, "w") as z:
        for path, content in files.items():
            z.writestr(path, content)
    output.seek(0)
    return output


def synthetic_workbook_with_shape(
    *, extra_rows=False, unread_tail=False, end_row=1, hidden_state=None
):
    from xml.etree import ElementTree as ET

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "表"
    ws["A1"] = "考勤表"
    ws["A2"] = "姓名"
    ws["B2"] = "日期"
    if extra_rows or unread_tail:
        ws["A4"] = "末尾"
    if extra_rows:
        ws.print_area = "A1:B2"
    if hidden_state:
        hidden = wb.create_sheet("Internal")
        hidden.append(["Synthetic internal", 1])
        hidden.sheet_state = hidden_state
    original = BytesIO()
    wb.save(original)
    with ZipFile(package()) as fixture:
        drawing = fixture.read("xl/drawings/drawing1.xml")
        drawing = (
            drawing.replace(b"oneCellAnchor", b"twoCellAnchor")
            .replace(b"<x:colOff>1</x:colOff>", b"<x:colOff>0</x:colOff>")
            .replace(b"<x:rowOff>2</x:rowOff>", b"<x:rowOff>0</x:rowOff>")
            .replace(
                b'<x:ext cx="100" cy="200"/>',
                (
                    f"<x:to><x:col>0</x:col><x:colOff>0</x:colOff><x:row>{end_row}</x:row>"
                    f"<x:rowOff>{0 if end_row else 1}</x:rowOff></x:to>"
                ).encode(),
            )
        )
        rels = fixture.read("xl/worksheets/_rels/sheet1.xml.rels")
    output = BytesIO()
    spreadsheet = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relationships = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    contenttypes = "http://schemas.openxmlformats.org/package/2006/content-types"
    with ZipFile(BytesIO(original.getvalue())) as old, ZipFile(output, "w") as new:
        for item in old.infolist():
            content = old.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = ET.fromstring(content)
                ET.SubElement(root, f"{{{spreadsheet}}}drawing", {f"{{{relationships}}}id": "r2"})
                content = ET.tostring(root, encoding="utf-8")
            if item.filename == "[Content_Types].xml":
                root = ET.fromstring(content)
                ET.SubElement(
                    root,
                    f"{{{contenttypes}}}Override",
                    {
                        "PartName": "/xl/drawings/drawing1.xml",
                        "ContentType": "application/vnd.openxmlformats-officedocument.drawing+xml",
                    },
                )
                content = ET.tostring(root, encoding="utf-8")
            new.writestr(item, content)
        new.writestr("xl/drawings/drawing1.xml", drawing)
        new.writestr("xl/worksheets/_rels/sheet1.xml.rels", rels)
    return output.getvalue()
