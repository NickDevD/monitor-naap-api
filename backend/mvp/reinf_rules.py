"""Regras da conciliação EFD-Reinf (R-4010) x empenhos pagos, sem IA e sem alterar os dados de origem.

Cada beneficiário é um grupo que junta lançamentos dos dois lados que tenham em comum o código do fornecedor no
sistema contábil, o CPF/CNPJ ou o nome normalizado (o relatório corta o nome em 50 caracteres; nome cortado casa pelo
começo). A comparação é do total pago no período (elementos marcados) com a soma do valor bruto dos eventos:

- conferido: os dois lados somam o mesmo valor;
- divergente: os dois lados existem e a soma difere (mostra a diferença contábil - Reinf);
- nao_reinf: pago num elemento marcado e sem evento na Reinf;
- nao_contabil: evento na Reinf sem pagamento no relatório.

Avisos não mudam o status: possível lançamento duplicado na Reinf, mesmo nome com códigos ou CPFs diferentes,
pagamento em elemento não marcado e mais de uma natureza de rendimento.
"""
import io
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .reinf_reader import norm

TOLERANCE = 0.005
STATUSES = ("divergente", "nao_reinf", "nao_contabil", "conferido")
LABELS = {"conferido": "CONFERIDO", "divergente": "DIVERGENTE", "nao_reinf": "NÃO LOCALIZADO NA REINF",
          "nao_contabil": "NÃO LOCALIZADO NO CONTÁBIL"}
MIN_PREFIX = 12


class _Union:
    def __init__(self, size):
        self.parent = list(range(size))

    def find(self, item):
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


def mask_doc(doc: str | None) -> str | None:
    if not doc:
        return None
    if len(doc) == 11:
        return f"***.{doc[3:6]}.{doc[6:9]}-**"
    if len(doc) == 14:
        return f"{doc[:2]}.{doc[2:5]}.{doc[5:8]}/{doc[8:12]}-{doc[12:]}"
    return doc


def _cents(value: float) -> float:
    return round(value + 0.0, 2)


def reconcile(ledger: dict | None, events: dict | None, elements: list[str], justifications: dict | None = None) -> dict:
    """Resultado completo da conferência. Sem um dos lados, devolve só o que já dá para mostrar."""
    justifications = justifications or {}
    selected = set(elements or [])
    ledger_rows = list((ledger or {}).get("rows") or [])
    event_rows = list((events or {}).get("rows") or [])
    if not ledger_rows or not event_rows:
        return {"ready": False, "groups": [], "summary": summary_of([], ledger, events, selected)}

    items = [("L", row) for row in ledger_rows] + [("E", row) for row in event_rows]
    union = _Union(len(items))
    owners = {}

    def link(key, index):
        if key in owners:
            union.join(owners[key], index)
        else:
            owners[key] = index

    full_names = {}
    for index, (side, row) in enumerate(items):
        if row.get("code"):
            link("c:" + row["code"], index)
        if row.get("doc"):
            link("d:" + row["doc"], index)
        name = norm(row.get("name"))
        if name and not (side == "L" and row.get("truncated")):
            link("n:" + name, index)
            full_names.setdefault(name, index)
    # Nome cortado no relatório: casa pelo começo quando só um nome completo começa assim.
    for index, (side, row) in enumerate(items):
        prefix = norm(row.get("name"))
        if side == "L" and row.get("truncated") and len(prefix) >= MIN_PREFIX:
            matches = [i for name, i in full_names.items() if name.startswith(prefix)]
            if len(matches) == 1:
                union.join(index, matches[0])
            else:
                link("p:" + prefix, index)

    buckets = defaultdict(list)
    for index in range(len(items)):
        buckets[union.find(index)].append(index)

    groups = []
    for members in buckets.values():
        ledger_part = [items[i][1] for i in members if items[i][0] == "L"]
        event_part = [items[i][1] for i in members if items[i][0] == "E"]
        chosen = [r for r in ledger_part if r["element"] in selected]
        others = [r for r in ledger_part if r["element"] not in selected]
        if not chosen and not event_part:
            continue  # só pagamentos de elementos fora da conferência
        paid = _cents(sum(r["amount"] for r in chosen))
        paid_other = _cents(sum(r["amount"] for r in others))
        gross = _cents(sum(r["gross"] for r in event_part))
        notes = []
        if not event_part:
            status, difference = "nao_reinf", paid
        elif not ledger_part:
            status, difference = "nao_contabil", -gross
        elif chosen and abs(paid - gross) <= TOLERANCE:
            status, difference = "conferido", 0.0
        elif others and abs(paid + paid_other - gross) <= TOLERANCE:
            status, difference = "conferido", 0.0
            notes.append("A soma só fecha com o pagamento no elemento " +
                         ", ".join(sorted({r["element"] for r in others})) + ", que não está marcado.")
        else:
            base = paid if chosen else paid_other
            status, difference = "divergente", _cents(base - gross)
            if not chosen:
                notes.append("O pagamento está no elemento " + ", ".join(sorted({r["element"] for r in others})) +
                             ", que não está marcado.")

        codes = sorted({r["code"] for r in ledger_part + event_part if r.get("code")}, key=lambda c: int(c))
        docs = sorted({r["doc"] for r in ledger_part + event_part if r.get("doc")})
        ledger_codes = {r["code"] for r in ledger_part if r.get("code")}
        if len(ledger_codes) > 1:
            notes.append(f"O mesmo beneficiário aparece com {len(ledger_codes)} códigos no sistema contábil "
                         f"({', '.join(sorted(ledger_codes, key=int))}): pode ser cadastro duplicado ou homônimo.")
        if len(docs) > 1:
            notes.append(f"{len(docs)} CPFs/CNPJs diferentes com o mesmo nome: confira se são pessoas distintas.")
        match = None
        if ledger_part and event_part:
            ledger_keys = ({"c:" + r["code"] for r in ledger_part if r.get("code")} |
                           {"d:" + r["doc"] for r in ledger_part if r.get("doc")})
            event_keys = ({"c:" + r["code"] for r in event_part if r.get("code")} |
                          {"d:" + r["doc"] for r in event_part if r.get("doc")})
            common = ledger_keys & event_keys
            match = "codigo" if any(k.startswith("c:") for k in common) else "cpf" if common else "nome"
        seen, duplicates = defaultdict(int), 0
        for r in event_part:
            seen[(r.get("nature"), r["gross"], r.get("date"), r.get("commitment"), r.get("settlement"),
                  r.get("installment"), r.get("doc") or r.get("code") or norm(r.get("name")))] += 1
        duplicates = sum(count - 1 for count in seen.values() if count > 1)
        if duplicates:
            notes.append(f"{duplicates} lançamento(s) repetido(s) na Reinf com mesmo valor, data e natureza: "
                         "possível duplicidade.")
        natures = sorted({r.get("nature") for r in event_part if r.get("nature")})
        if len(natures) > 1:
            notes.append("Mais de uma natureza de rendimento: " + ", ".join(natures) + ".")

        if codes:
            key = "c:" + codes[0]
        elif docs:
            key = "d:" + docs[0]
        else:
            key = "n:" + norm((event_part or ledger_part)[0].get("name"))[:60]
        name = next((r["name"] for r in event_part if r.get("name")), None) or \
            next((r["name"] for r in ledger_part if r.get("name")), "(sem nome)")
        justification = justifications.get(key)
        groups.append({
            "key": key, "name": name, "codes": codes, "docs": [mask_doc(d) for d in docs],
            "status": status, "label": LABELS[status], "match": match, "paid": paid, "paid_other": paid_other, "gross": gross,
            "tax": _cents(sum(r.get("tax") or 0 for r in event_part)), "difference": difference,
            "natures": natures, "elements": sorted({r["element"] for r in ledger_part}),
            "notes": notes, "justification": justification if status != "conferido" else None,
            "ledger": [{"element": r["element"], "name": r["name"], "code": r.get("code"), "amount": r["amount"]}
                       for r in ledger_part],
            "events": [{"name": r.get("name"), "code": r.get("code"), "doc": mask_doc(r.get("doc")),
                        "nature": r.get("nature"), "gross": r["gross"], "tax": r.get("tax") or 0,
                        "date": r.get("date"), "commitment": r.get("commitment"), "settlement": r.get("settlement"),
                        "installment": r.get("installment")} for r in event_part],
        })
    order = {status: position for position, status in enumerate(STATUSES)}
    groups.sort(key=lambda g: (order[g["status"]], g["justification"] is not None, -abs(g["difference"]), norm(g["name"])))
    return {"ready": True, "groups": groups, "summary": summary_of(groups, ledger, events, selected)}


def summary_of(groups, ledger, events, selected) -> dict:
    counts = {status: 0 for status in STATUSES}
    for group in groups:
        counts[group["status"]] += 1
    attention = sum(1 for g in groups if g["status"] != "conferido" and not g["justification"])
    ledger_rows = (ledger or {}).get("rows") or []
    event_rows = (events or {}).get("rows") or []
    return {
        "counts": counts, "attention": attention, "justified": sum(1 for g in groups if g["justification"]),
        "groups": len(groups),
        "paid": _cents(sum(r["amount"] for r in ledger_rows if r["element"] in selected)),
        "gross": _cents(sum(r["gross"] for r in event_rows)),
        "ledger_rows": len(ledger_rows), "event_rows": len(event_rows),
    }


def header_warnings(ledger: dict | None, events: dict | None, cnpj: str | None) -> list[str]:
    warnings = []
    if ledger and cnpj and ledger.get("cnpj") and ledger["cnpj"] != cnpj:
        warnings.append("O CNPJ do relatório contábil é diferente do CNPJ do cliente escolhido.")
    contributors = (events or {}).get("contributors") or []
    if ledger and ledger.get("cnpj") and contributors and not any(
            c == ledger["cnpj"] or ledger["cnpj"].startswith(c) for c in contributors):
        warnings.append("O contribuinte dos eventos da Reinf não é o mesmo CNPJ do relatório contábil.")
    others = (events or {}).get("other_events") or {}
    if others:
        warnings.append("Eventos que não são R-4010 foram ignorados: " +
                        ", ".join(f"{count} {kind}" for kind, count in sorted(others.items())) + ".")
    return warnings


def to_xlsx(check: dict, result: dict) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Conciliação"
    sheet.append([f"Conciliação EFD-Reinf R-4010 x empenhos pagos · {check['client']} · {check['period'][:7]}"])
    sheet["A1"].font = Font(bold=True, size=12)
    sheet.append([])
    header = ["Situação", "Justificativa", "Beneficiário", "Código(s)", "CPF/CNPJ", "Elementos", "Pago no contábil",
              "Pago em elemento não marcado", "Bruto na Reinf", "IR retido", "Diferença (contábil - Reinf)",
              "Natureza(s)", "Avisos"]
    sheet.append(header)
    for cell in sheet[3]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0B5D57")
    fills = {"conferido": "E7F5EE", "divergente": "FDECEC", "nao_reinf": "FFF4E0", "nao_contabil": "FFF4E0"}
    for group in result["groups"]:
        sheet.append([group["label"], (group["justification"] or {}).get("text", ""), group["name"],
                      ", ".join(group["codes"]), ", ".join(d for d in group["docs"] if d), ", ".join(group["elements"]),
                      group["paid"], group["paid_other"] or None, group["gross"], group["tax"], group["difference"],
                      ", ".join(group["natures"]), " ".join(group["notes"])])
        sheet.cell(sheet.max_row, 1).fill = PatternFill("solid", fgColor=fills[group["status"]])
        for column in (7, 8, 9, 10, 11):
            sheet.cell(sheet.max_row, column).number_format = "#,##0.00"
    for column, width in zip("ABCDEFGHIJKLM", (26, 30, 40, 14, 18, 12, 16, 16, 16, 12, 18, 14, 70)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A4"
    detail = book.create_sheet("Lançamentos")
    detail.append(["Beneficiário", "Origem", "Elemento", "Código", "CPF/CNPJ", "Natureza", "Valor", "IR retido", "Data",
                   "Empenho", "Liquidação", "Parcela"])
    for cell in detail[1]:
        cell.font = Font(bold=True)
    for group in result["groups"]:
        for row in group["ledger"]:
            detail.append([group["name"], "Contábil", row["element"], row["code"], None, None, row["amount"]])
        for row in group["events"]:
            detail.append([group["name"], "Reinf", None, row["code"], row["doc"], row["nature"], row["gross"], row["tax"],
                           row["date"], row["commitment"], row["settlement"], row["installment"]])
    for column, width in zip("ABCDEFGHIJKL", (40, 10, 10, 10, 18, 10, 14, 12, 12, 10, 10, 8)):
        detail.column_dimensions[column].width = width
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
