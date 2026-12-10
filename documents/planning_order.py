from io import BytesIO
from pathlib import Path
from xml.dom import minidom
from zipfile import ZIP_DEFLATED, ZipFile

from .planning import period_label


TEMPLATE = Path(__file__).parent / "document_templates" / "monthly_plan_order.docx"


def text(node):
    return "".join(child.data for item in node.getElementsByTagName("w:t") for child in item.childNodes)


def set_text(node, value):
    for child in list(node.childNodes):
        node.removeChild(child)
    node.setAttribute("xml:space", "preserve")
    node.appendChild(node.ownerDocument.createTextNode(value))


def replace_text(root, old, new):
    # Word splits text across runs. Replace only the affected text, keeping run properties.
    for paragraph in root.getElementsByTagName("w:p"):
        while old in text(paragraph):
            start = text(paragraph).index(old)
            end = start + len(old)
            offset = 0
            inserted = False
            for node in paragraph.getElementsByTagName("w:t"):
                value = "".join(child.data for child in node.childNodes)
                next_offset = offset + len(value)
                if next_offset > start and offset < end:
                    left = value[:max(0, start - offset)]
                    right = value[max(0, end - offset):] if end < next_offset else ""
                    set_text(node, left + (new if not inserted else "") + right)
                    inserted = True
                offset = next_offset


def fill_cell(cell, values):
    prototype = cell.getElementsByTagName("w:p")[0].cloneNode(True)
    for node in list(cell.childNodes):
        if node.nodeName != "w:tcPr":
            cell.removeChild(node)
    for value in values:
        paragraph = prototype.cloneNode(True)
        runs = paragraph.getElementsByTagName("w:r")
        run = runs[0].cloneNode(True) if runs else cell.ownerDocument.createElement("w:r")
        for node in list(paragraph.childNodes):
            if node.nodeName != "w:pPr":
                paragraph.removeChild(node)
        for node in list(run.childNodes):
            if node.nodeName != "w:rPr":
                run.removeChild(node)
        t = cell.ownerDocument.createElement("w:t")
        set_text(t, value)
        run.appendChild(t)
        paragraph.appendChild(run)
        cell.appendChild(paragraph)


def prepare_template(source, destination=TEMPLATE):
    """Retain the supplied layout, removing historical staff and task contents."""
    with ZipFile(source) as original, ZipFile(destination, "w", ZIP_DEFLATED) as target:
        for entry in original.infolist():
            data = original.read(entry.filename)
            if entry.filename == "word/document.xml":
                root = minidom.parseString(data)
                replace_text(root, "«03» ноября 2026 года", "«__» __________ ____ года")
                replace_text(root, "01-04-01-33", "01-04-01-")
                replace_text(root, "ноябрь 2026 г.", "{{PERIOD}}")
                replace_text(root, "Шестаков Е.А.", "{{DIRECTOR}}")
                table = root.getElementsByTagName("w:tbl")[0]
                rows = list(table.getElementsByTagName("w:tr"))
                for row in rows[2:]:
                    table.removeChild(row)
                for cell in rows[1].getElementsByTagName("w:tc"):
                    fill_cell(cell, ["{{VALUE}}"])
                data = root.toxml(encoding="UTF-8")
            elif entry.filename.startswith("word/header") and entry.filename.endswith(".xml"):
                root = minidom.parseString(data)
                replace_text(root, "«03» ноября 2026 г.", "«__» __________ ____ г.")
                replace_text(root, "01-04-01-33", "01-04-01-")
                data = root.toxml(encoding="UTF-8")
            target.writestr(entry, data)


def build_order(period, plans):
    output = BytesIO()
    with ZipFile(TEMPLATE) as original, ZipFile(output, "w", ZIP_DEFLATED) as target:
        document = minidom.parseString(original.read("word/document.xml"))
        numbering = minidom.parseString(original.read("word/numbering.xml"))
        replace_text(document, "{{PERIOD}}", period_label(period))
        replace_text(document, "{{DIRECTOR}}", period.director_signature)
        table = document.getElementsByTagName("w:tbl")[0]
        rows = list(table.getElementsByTagName("w:tr"))
        prototype = rows[1]
        table.removeChild(prototype)
        header_properties = rows[0].getElementsByTagName("w:trPr")[0]
        if not header_properties.getElementsByTagName("w:tblHeader"):
            header_properties.appendChild(document.createElement("w:tblHeader"))
        next_num = max(int(n.getAttribute("w:numId")) for n in numbering.getElementsByTagName("w:num")) + 1
        source_id = prototype.getElementsByTagName("w:numId")[0].getAttribute("w:val")
        source_num = next(n for n in numbering.getElementsByTagName("w:num") if n.getAttribute("w:numId") == source_id)
        previous_department = None
        for plan in plans:
            row = prototype.cloneNode(True)
            cells = row.getElementsByTagName("w:tc")
            values = [[plan.department_name], [plan.position], [plan.full_name], [task.text for task in plan.tasks.all()]]
            for cell, content in zip(cells, values):
                fill_cell(cell, content)
            properties = cells[0].getElementsByTagName("w:tcPr")[0]
            merge = document.createElement("w:vMerge")
            if previous_department == plan.department_name:
                fill_cell(cells[0], [""])
            else:
                merge.setAttribute("w:val", "restart")
            properties.appendChild(merge)
            previous_department = plan.department_name
            num = source_num.cloneNode(True)
            num.setAttribute("w:numId", str(next_num))
            for old in list(num.getElementsByTagName("w:lvlOverride")):
                num.removeChild(old)
            override = numbering.createElement("w:lvlOverride")
            override.setAttribute("w:ilvl", "0")
            start = numbering.createElement("w:startOverride")
            start.setAttribute("w:val", "1")
            override.appendChild(start)
            num.appendChild(override)
            numbering.documentElement.appendChild(num)
            for item in cells[3].getElementsByTagName("w:numId"):
                item.setAttribute("w:val", str(next_num))
            next_num += 1
            table.appendChild(row)
        for entry in original.infolist():
            data = original.read(entry.filename)
            if entry.filename == "word/document.xml":
                data = document.toxml(encoding="UTF-8")
            elif entry.filename == "word/numbering.xml":
                data = numbering.toxml(encoding="UTF-8")
            target.writestr(entry, data)
    return output.getvalue()
