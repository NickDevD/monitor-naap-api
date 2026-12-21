"""Leitura dos arquivos da conciliação EFD-Reinf, sem IA.

Lado contábil: relatório "Empenhos pagos" do Fiorilli (Contas Web) em PDF. O texto vem desenhado várias vezes no
mesmo lugar (negrito simulado), então a leitura trabalha caractere a caractere com a posição na página e descarta as
cópias sobrepostas. Cada linha "Elemento" abre um grupo; cada linha "Fornecedor" traz nome (cortado em 50 caracteres,
com o código interno "(cod:N)" quando cabe) e o valor pago. A leitura só é aceita se a soma dos fornecedores fechar
com cada elemento e com o TOTAL GERAL.

Lado Reinf: XML dos eventos R-4010 (evento solto, lote ou .zip com vários XML, leiaute 2.01.x) ou planilha (.xlsx ou
.csv) no modelo da tela, com código do fornecedor, CPF/CNPJ, nome, natureza e valor bruto.
"""
import csv
import io
import re
import unicodedata
import zipfile
from datetime import date, datetime
from xml.etree import ElementTree

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from pdfminer.high_level import extract_pages
from pdfminer.layout import LTChar

MAX_ROWS = 20000
MAX_ZIP_FILES = 5000
MAX_ZIP_BYTES = 80 * 1024 * 1024
AMOUNT = re.compile(r"^-?[\d.]+,\d{2}$")
CODE = re.compile(r"\s*\(cod:(\d+)\)\s*$", re.I)
CUT_CODE = re.compile(r"\s*\((c|co|cod|cod:\d*)\s*$", re.I)
DOC = re.compile(r"\b(\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})\b")
PERIOD = re.compile(r"(\d{2}/\d{2}/\d{4})\s+A\s+(\d{2}/\d{2}/\d{4})")
NAME_WIDTH = 50


class Unreadable(ValueError):
    """O arquivo não tem o formato esperado; a mensagem vai direto para a tela."""


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ]", " ", text)).strip().upper()


def digits(text) -> str:
    return re.sub(r"\D", "", str(text or ""))


def money(text) -> float:
    if isinstance(text, (int, float)):
        return round(float(text), 2)
    raw = str(text or "").strip().replace("R$", "").replace(" ", "")
    if not raw:
        raise ValueError("vazio")
    negative = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    value = float(raw)
    return round(-value if negative else value, 2)


# ---------- Relatório de empenhos pagos (PDF) ----------

def _page_lines(page):
    chars = []

    def walk(item):
        if isinstance(item, LTChar):
            chars.append(item)
        elif hasattr(item, "__iter__"):
            for child in item:
                walk(child)

    walk(page)
    kept, seen = [], set()
    for char in chars:
        text = char.get_text()
        x, y = round(char.x0), round(char.y0)
        if any((text, x + dx, y + dy) in seen for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
            continue  # cópia do mesmo caractere desenhada por cima (negrito simulado)
        seen.add((text, x, y))
        kept.append(char)
    kept.sort(key=lambda c: (-c.y0, c.x0))
    rows = []
    for char in kept:
        if rows and abs(rows[-1][0] - char.y0) <= 2.5:
            rows[-1][1].append(char)
        else:
            rows.append([char.y0, [char]])
    lines = []
    for _, row in rows:
        row.sort(key=lambda c: c.x0)
        chunks, text, last = [], "", None
        for char in row:
            gap = None if last is None else char.x0 - last
            if gap is not None and gap > 12:
                chunks.append(text.strip())
                text = ""
            elif gap is not None and gap > char.width * 0.6:
                text += " "
            text += char.get_text()
            last = char.x1
        chunks.append(text.strip())
        lines.append([chunk for chunk in chunks if chunk])
    return lines


def _merge_split_lines(lines):
    """O Fiorilli às vezes desenha a descrição do elemento meio ponto acima da linha: junta com a vizinha."""
    merged = []
    for chunks in lines:
        if merged and chunks and chunks[0] not in ("Elemento", "Fornecedor") and merged[-1] and merged[-1][0] == "Elemento" \
                and len(merged[-1]) < 4 and not AMOUNT.match(chunks[-1]):
            merged[-1] = merged[-1][:2] + chunks + merged[-1][2:]
            continue
        if merged and chunks and chunks[0] == "Elemento" and merged[-1] and merged[-1][0] not in ("Elemento", "Fornecedor") \
                and len(merged[-1]) == 1 and not AMOUNT.match(merged[-1][0]) and not merged[-1][0].startswith("Emp."):
            description = merged.pop()[0]
            chunks = chunks[:2] + [description] + chunks[2:]
        merged.append(chunks)
    return merged


def read_ledger(content: bytes) -> dict:
    try:
        pages = list(extract_pages(io.BytesIO(content)))
    except Exception as exc:  # noqa: BLE001 - qualquer falha do leitor vira mensagem amigável
        raise Unreadable("Não foi possível abrir o PDF. Gere o relatório de novo no sistema contábil.") from exc
    entity = cnpj = start = end = None
    elements, rows, ignored = [], [], 0
    total = None
    current = None
    for page in pages:
        for chunks in _merge_split_lines(_page_lines(page)):
            line = " ".join(chunks)
            if entity is None and chunks and not cnpj and len(chunks) == 1 and line.isupper() and len(line) > 5:
                entity = line
            if cnpj is None and re.fullmatch(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", chunks[0] if chunks else ""):
                cnpj = digits(chunks[0])
            found = PERIOD.search(line)
            if found and "EMPENHOS PAGOS" in norm(line):
                start, end = (datetime.strptime(item, "%d/%m/%Y").date() for item in found.groups())
            head = chunks[0] if chunks else ""
            value = chunks[-1] if chunks and AMOUNT.match(chunks[-1]) else None
            if head == "Elemento" and value:
                code = next((c for c in chunks[1:-1] if re.fullmatch(r"\d{1,3}", c)), "")
                label = " ".join(c for c in chunks[1:-1] if c != code)
                current = {"code": code.zfill(2), "name": re.sub(r"\s+", " ", label).strip(), "total": money(value)}
                elements.append(current)
            elif head == "Fornecedor" and value:
                if current is None:
                    raise Unreadable("O PDF tem fornecedor antes do primeiro elemento. Confira se é o relatório de empenhos pagos.")
                raw = re.sub(r"\s+", " ", " ".join(chunks[1:-1])).strip()
                match = CODE.search(raw)
                code = match.group(1) if match else None
                name = raw[:match.start()] if match else CUT_CODE.sub("", raw)
                doc_match = DOC.search(name)
                rows.append({
                    "element": current["code"], "name": name.strip(" -"), "code": code,
                    "doc": digits(doc_match.group(1)) if doc_match else None,
                    "truncated": match is None and len(raw) >= NAME_WIDTH - 2,
                    "amount": money(value),
                })
            elif norm(head).startswith("TOTAL GERAL") and value:
                total = money(value)
            elif value and head not in ("Elemento", "Fornecedor"):
                ignored += 1
    if not elements or not rows:
        raise Unreadable("Não encontrei elementos e fornecedores no PDF. Envie o relatório \"Empenhos pagos\" do "
                         "sistema contábil, agrupado por elemento e fornecedor.")
    if len(rows) > MAX_ROWS:
        raise Unreadable("O relatório tem fornecedores demais para uma conferência. Divida por período.")
    problems = []
    for element in elements:
        soma = round(sum(r["amount"] for r in rows if r["element"] == element["code"]), 2)
        if abs(soma - element["total"]) > 0.005:
            problems.append(f"elemento {element['code']}: fornecedores somam {soma:,.2f}, total do elemento {element['total']:,.2f}")
    soma_geral = round(sum(e["total"] for e in elements), 2)
    if total is not None and abs(soma_geral - total) > 0.005:
        problems.append(f"elementos somam {soma_geral:,.2f}, TOTAL GERAL {total:,.2f}")
    if problems:
        raise Unreadable("A leitura do PDF não fechou, então não foi usada: " + "; ".join(problems[:3]) +
                         ". Avise a administração e envie o arquivo para ajuste do leitor.")
    return {
        "kind": "empenhos-pagos", "entity": entity, "cnpj": cnpj,
        "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
        "total": total if total is not None else soma_geral, "elements": elements, "rows": rows,
        "ignored_lines": ignored,
    }


# ---------- Eventos R-4010 (XML) ----------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(node, name):
    return next((c for c in node if _local(c.tag) == name), None)


def _text(node, name):
    child = _child(node, name) if node is not None else None
    return (child.text or "").strip() if child is not None and child.text else None


def _xml_documents(content: bytes):
    if content[:4] == b"PK\x03\x04":
        try:
            archive = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile as exc:
            raise Unreadable("O arquivo .zip está corrompido.") from exc
        members = [m for m in archive.infolist() if m.filename.lower().endswith(".xml") and not m.is_dir()]
        if len(members) > MAX_ZIP_FILES or sum(m.file_size for m in members) > MAX_ZIP_BYTES:
            raise Unreadable("O .zip tem arquivos demais. Envie só os XML dos eventos R-4010 do período.")
        if not members:
            raise Unreadable("O .zip não tem arquivos XML.")
        for member in members:
            yield archive.read(member)
    else:
        yield content


def _parse_xml(document: bytes):
    head = document[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise Unreadable("O XML tem declarações (DOCTYPE/ENTITY) que não são aceitas por segurança.")
    try:
        return ElementTree.fromstring(document)
    except ElementTree.ParseError as exc:
        raise Unreadable("O XML está incompleto ou corrompido.") from exc


def read_events_xml(content: bytes) -> dict:
    rows, periods, contributors, others = [], set(), set(), {}
    for document in _xml_documents(content):
        root = _parse_xml(document)
        for event in root.iter():
            kind = _local(event.tag)
            if kind.startswith("evt") and kind != "evtRetPF":
                others[kind] = others.get(kind, 0) + 1
                continue
            if kind != "evtRetPF":
                continue
            ide = _child(event, "ideEvento")
            period = _text(ide, "perApur")
            if period:
                periods.add(period[:7])
            contri = _child(event, "ideContri")
            estab = _child(event, "ideEstab")
            inscription = _text(estab, "nrInscEstab") or _text(contri, "nrInsc")
            if inscription:
                contributors.add(digits(inscription))
            for benef in (c for c in (estab if estab is not None else []) if _local(c.tag) == "ideBenef"):
                doc = digits(_text(benef, "cpfBenef") or _text(benef, "cnpjBenef"))
                name = _text(benef, "nmBenef")
                for pgto in (c for c in benef if _local(c.tag) == "idePgto"):
                    nature = _text(pgto, "natRend")
                    note = _text(pgto, "observ")
                    for info in (c for c in pgto if _local(c.tag) == "infoPgto"):
                        try:
                            gross = money(_text(info, "vlrRendBruto"))
                        except ValueError:
                            raise Unreadable("Um evento R-4010 está sem valor bruto (vlrRendBruto).") from None
                        tax = _text(info, "vlrIR")
                        rows.append({
                            "doc": doc or None, "code": None, "name": name, "nature": nature,
                            "gross": gross, "tax": money(tax) if tax else 0.0,
                            "date": _text(info, "dtFG"), "commitment": None, "settlement": None, "installment": None,
                            "note": _text(info, "observ") or note,
                        })
                        if len(rows) > MAX_ROWS:
                            raise Unreadable("Eventos demais em um só envio. Divida por período.")
    if not rows:
        found = ", ".join(f"{count} {kind}" for kind, count in others.items())
        raise Unreadable("Não encontrei eventos R-4010 (evtRetPF) no arquivo" + (f" (encontrei: {found})" if found else "") + ".")
    return {"kind": "xml", "periods": sorted(periods), "contributors": sorted(contributors), "rows": rows,
            "other_events": others}


# ---------- Eventos R-4010 (planilha) ----------

COLUMNS = {
    "code": ("CODIGO FORNECEDOR", "COD FORNECEDOR", "CODIGO", "COD"),
    "doc": ("CPF CNPJ", "CPF", "CNPJ", "INSCRICAO", "CPF DO BENEFICIARIO"),
    "name": ("NOME", "BENEFICIARIO", "FORNECEDOR", "RAZAO SOCIAL", "NOME RAZAO SOCIAL FORNECEDOR"),
    "nature": ("NATUREZA DO RENDIMENTO", "NATUREZA", "NAT RENDIMENTO", "CNR", "COD NATUREZA"),
    "gross": ("VALOR BRUTO", "VLR BRUTO", "BRUTO", "VLR BRUTO F7", "RENDIMENTO BRUTO"),
    "tax": ("IR RETIDO", "VLR IR RETIDO", "IRRF", "VALOR IR"),
    "date": ("DATA DO PAGAMENTO", "DATA PAGAMENTO", "DATA", "DT PAGAMENTO", "FATO GERADOR"),
    "commitment": ("EMPENHO", "EMP"),
    "settlement": ("LIQUIDACAO", "LIQ"),
    "installment": ("PARCELA", "PARC"),
}
TEMPLATE_HEADERS = ["Código fornecedor", "CPF/CNPJ", "Nome", "Natureza do rendimento", "Valor bruto", "IR retido",
                    "Data do pagamento", "Empenho", "Liquidação", "Parcela"]


def _column_of(header: str):
    key = norm(header)
    if not key:
        return None
    for field, aliases in COLUMNS.items():
        if key in aliases:
            return field
    for field, aliases in COLUMNS.items():
        if any(len(alias) > 4 and key.startswith(alias) for alias in aliases):
            return field
    return None


def _table(rows_iter):
    rows = []
    for row in rows_iter:
        rows.append(["" if v is None else v for v in row])
        if len(rows) > MAX_ROWS + 30:
            raise Unreadable("A planilha tem linhas demais para uma conferência.")
    for index, row in enumerate(rows[:30]):
        mapping = {}
        for position, cell in enumerate(row):
            field = _column_of(str(cell))
            if field and field not in mapping:
                mapping[field] = position
        if "gross" in mapping and ({"code", "doc", "name"} & mapping.keys()):
            return mapping, rows[index + 1:]
    raise Unreadable("Não achei o cabeçalho da planilha. Use o modelo da tela: é preciso a coluna \"Valor bruto\" e "
                     "pelo menos uma entre \"Código fornecedor\", \"CPF/CNPJ\" e \"Nome\".")


def _cell_date(value):
    if isinstance(value, (datetime, date)):
        return (value.date() if isinstance(value, datetime) else value).isoformat()
    text = str(value or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def read_events_sheet(content: bytes, name: str) -> dict:
    if name.lower().endswith((".xlsx", ".xlsm")):
        try:
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise Unreadable("Não foi possível abrir a planilha. Salve de novo como .xlsx.") from exc
        mapping, data = _table(book.worksheets[0].iter_rows(values_only=True))
    else:
        text = None
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise Unreadable("Não foi possível ler o CSV.")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t") if text.strip() else csv.excel
        mapping, data = _table(csv.reader(io.StringIO(text), dialect))
    rows = []
    for line, row in enumerate(data, start=2):
        def get(field):
            position = mapping.get(field)
            return row[position] if position is not None and position < len(row) else ""
        if not any(str(v).strip() for v in row):
            continue
        raw_gross = get("gross")
        if str(raw_gross).strip() == "":
            continue  # linha de total ou observação
        try:
            gross = money(raw_gross)
        except ValueError:
            raise Unreadable(f"Valor bruto inválido na linha {line} da planilha: {str(raw_gross)[:30]}") from None
        code = digits(get("code")) or None
        doc = digits(get("doc")) or None
        name_value = re.sub(r"\s+", " ", str(get("name") or "")).strip() or None
        if not (code or doc or name_value):
            if norm(" ".join(str(v) for v in row)).startswith("TOTAL"):
                continue
            raise Unreadable(f"A linha {line} da planilha tem valor sem código, CPF/CNPJ ou nome.")
        tax = get("tax")
        try:
            tax = money(tax) if str(tax).strip() else 0.0
        except ValueError:
            tax = 0.0
        rows.append({"doc": doc, "code": code, "name": name_value, "nature": digits(get("nature")) or None,
                     "gross": gross, "tax": tax, "date": _cell_date(get("date")),
                     "commitment": str(get("commitment")).strip() or None,
                     "settlement": str(get("settlement")).strip() or None,
                     "installment": str(get("installment")).strip() or None, "note": None})
    if not rows:
        raise Unreadable("A planilha não tem lançamentos com valor bruto.")
    return {"kind": "planilha", "periods": [], "contributors": [], "rows": rows, "other_events": {}}


def read_events(name: str, content: bytes) -> dict:
    lower = name.lower()
    head = content[:512].lstrip(b"\xef\xbb\xbf \r\n\t")
    if lower.endswith(".xml") or head.startswith(b"<"):
        return read_events_xml(content)
    if lower.endswith(".zip"):
        return read_events_xml(content)
    if lower.endswith((".xlsx", ".xlsm", ".csv", ".txt")):
        return read_events_sheet(content, name)
    if lower.endswith(".xls"):
        raise Unreadable("Planilhas .xls antigas não são aceitas. Salve como .xlsx.")
    raise Unreadable("Envie os eventos da Reinf em XML (ou .zip com os XML) ou na planilha modelo (.xlsx ou .csv).")


def template_xlsx() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Eventos R-4010"
    sheet.append(TEMPLATE_HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0B5D57")
    sheet.append(["381", "", "NOME DO FORNECEDOR (EXEMPLO, APAGUE)", "10002", 300.00, 0, "10/11/2026", "449", "9", "9"])
    for column, width in zip("ABCDEFGHIJ", (18, 18, 44, 22, 14, 12, 18, 12, 12, 10)):
        sheet.column_dimensions[column].width = width
    help_sheet = book.create_sheet("Como preencher")
    for line in (
        "Uma linha por lançamento da grade de receita do evento R-4010 (ou uma por fornecedor, com o total).",
        "Obrigatórios: Valor bruto e pelo menos um entre Código fornecedor, CPF/CNPJ e Nome.",
        "O Código fornecedor é o mesmo número que aparece como (cod:N) no relatório de empenhos pagos.",
        "Valores em reais, com vírgula ou ponto nos centavos. Datas em dd/mm/aaaa.",
        "Natureza do rendimento: o código CNR de 5 dígitos (ex.: 10002).",
    ):
        help_sheet.append([line])
    help_sheet.column_dimensions["A"].width = 110
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
