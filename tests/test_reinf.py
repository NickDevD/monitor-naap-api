"""Regras e leitores da conciliação EFD-Reinf (sem banco). Rodar: python -m unittest tests/test_reinf.py

Precisa das dependências de backend/mvp/requirements.txt (openpyxl e pdfminer.six).
"""
import io
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import load_workbook  # noqa: E402

from backend.mvp import reinf_reader, reinf_rules  # noqa: E402


def ledger(*rows):
    out = []
    for element, name, code, amount, *rest in rows:
        out.append({"element": element, "name": name, "code": code, "doc": None,
                    "truncated": bool(rest and rest[0]), "amount": amount})
    return {"rows": out, "elements": []}


def event(name=None, gross=0.0, code=None, doc=None, nature="10002", date="2026-11-10", commitment=None):
    return {"name": name, "gross": gross, "code": code, "doc": doc, "nature": nature, "tax": 0.0, "date": date,
            "commitment": commitment, "settlement": None, "installment": None}


def xml_event(cpf, name, *payments, period="2026-11"):
    pgto = "".join(f"<idePgto><natRend>{nat}</natRend><infoPgto><dtFG>2026-11-10</dtFG>"
                   f"<vlrRendBruto>{value}</vlrRendBruto><vlrIR>0,00</vlrIR></infoPgto></idePgto>"
                   for nat, value in payments)
    return (f'<Reinf xmlns="http://www.reinf.esocial.gov.br/schemas/evt4010PessoaFisica/v2_01_02">'
            f'<evtRetPF id="ID1"><ideEvento><perApur>{period}</perApur></ideEvento>'
            f'<ideContri><tpInsc>1</tpInsc><nrInsc>15359437</nrInsc></ideContri>'
            f'<ideEstab><tpInscEstab>1</tpInscEstab><nrInscEstab>15359437000193</nrInscEstab>'
            f'<ideBenef><cpfBenef>{cpf}</cpfBenef><nmBenef>{name}</nmBenef>{pgto}</ideBenef></ideEstab>'
            f'</evtRetPF></Reinf>')


class Rules(unittest.TestCase):
    def status(self, result):
        return {g["name"]: (g["status"], g["difference"]) for g in result["groups"]}

    def test_statuses(self):
        books = ledger(("36", "ABIMAEL JOSE DOS SANTOS", "381", 300.0), ("36", "MARIA SEM EVENTO", "10", 250.0),
                       ("04", "FOLHA DE PAGAMENTO", None, 9999.0, True))
        events = {"rows": [event(code="381", gross=250.0, name="ABIMAEL JOSE DOS SANTOS"),
                           event(name="SEM EMPENHO", gross=10.0)]}
        result = reinf_rules.reconcile(books, events, ["36"])
        self.assertEqual(self.status(result), {
            "ABIMAEL JOSE DOS SANTOS": ("divergente", 50.0), "MARIA SEM EVENTO": ("nao_reinf", 250.0),
            "SEM EMPENHO": ("nao_contabil", -10.0)})
        self.assertEqual(result["summary"]["attention"], 3)

    def test_name_match_ignores_accents_and_groups_payments(self):
        books = ledger(("36", "JOSÉ  DA SILVA", "5", 100.0), ("30", "JOSÉ DA SILVA", "5", 50.0))
        events = {"rows": [event(name="Jose da Silva", gross=100.0), event(name="JOSE DA SILVA", gross=50.0,
                                                                          date="2026-11-20")]}
        group, = reinf_rules.reconcile(books, events, ["36", "30"])["groups"]
        self.assertEqual((group["status"], group["match"], group["paid"]), ("conferido", "nome", 150.0))

    def test_unselected_element_closes_the_sum_with_note(self):
        books = ledger(("36", "ANA", "1", 100.0), ("14", "ANA", "1", 50.0))
        group, = reinf_rules.reconcile(books, {"rows": [event(code="1", gross=150.0)]}, ["36"])["groups"]
        self.assertEqual(group["status"], "conferido")
        self.assertTrue(any("elemento 14" in note for note in group["notes"]))

    def test_duplicate_and_homonym_warnings(self):
        books = ledger(("36", "ANA PAULA", "1260", 300.0), ("36", "ANA PAULA", "1949", 200.0))
        events = {"rows": [event(name="ANA PAULA", doc="11111111111", gross=300.0),
                           event(name="ANA PAULA", doc="22222222222", gross=200.0),
                           event(name="ANA PAULA", doc="22222222222", gross=200.0)]}
        group, = reinf_rules.reconcile(books, events, ["36"])["groups"]
        self.assertEqual((group["status"], group["difference"]), ("divergente", -200.0))
        text = " ".join(group["notes"])
        self.assertIn("2 códigos", text)
        self.assertIn("duplicidade", text)
        self.assertEqual(group["docs"], ["***.111.111-**", "***.222.222-**"])

    def test_truncated_name_matches_by_prefix(self):
        books = ledger(("36", "VANILDA QUEIROZ LINS - DE", None, 80.0, True))
        events = {"rows": [event(name="VANILDA QUEIROZ LINS - DESENVOLVIMENTO HUMANO", gross=80.0)]}
        group, = reinf_rules.reconcile(books, events, ["36"])["groups"]
        self.assertEqual(group["status"], "conferido")

    def test_justification_takes_item_out_of_attention(self):
        books = ledger(("36", "ANA", "1", 100.0))
        events = {"rows": [event(code="1", gross=90.0)]}
        result = reinf_rules.reconcile(books, events, ["36"], {"c:1": {"text": "Parcela isenta", "at": "2026-12-21"}})
        self.assertEqual(result["summary"]["attention"], 0)
        self.assertEqual(result["summary"]["justified"], 1)
        workbook = load_workbook(io.BytesIO(reinf_rules.to_xlsx({"client": "X", "period": "2026-11-01"}, result)))
        self.assertEqual(workbook.active["B4"].value, "Parcela isenta")

    def test_needs_both_sides(self):
        self.assertFalse(reinf_rules.reconcile(ledger(("36", "A", "1", 1.0)), None, ["36"])["ready"])


class Readers(unittest.TestCase):
    def test_xml_lote_and_zip(self):
        lote = ("<lote>" + xml_event("09881044405", "ABIMAEL", ("10002", "300,00")) +
                xml_event("12345678901", "MARIA", ("10002", "1.250,50"), ("10001", "10.00")) + "</lote>").encode()
        events = reinf_reader.read_events("lote.xml", lote)
        self.assertEqual([r["gross"] for r in events["rows"]], [300.0, 1250.5, 10.0])
        self.assertEqual(events["periods"], ["2026-11"])
        self.assertEqual(events["contributors"], ["15359437000193"])
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.xml", xml_event("1", "A", ("10002", "1,00")))
            archive.writestr("b.xml", xml_event("2", "B", ("10002", "2,00")))
        self.assertEqual(len(reinf_reader.read_events("eventos.zip", buffer.getvalue())["rows"]), 2)

    def test_xml_rejects_entities_and_other_events(self):
        with self.assertRaises(reinf_reader.Unreadable):
            reinf_reader.read_events("x.xml", b'<!DOCTYPE r [<!ENTITY a "b">]><r>&a;</r>')
        with self.assertRaisesRegex(reinf_reader.Unreadable, "evtRetPJ"):
            reinf_reader.read_events("x.xml", b"<Reinf><evtRetPJ/></Reinf>")

    def test_template_round_trip_and_csv(self):
        book = load_workbook(io.BytesIO(reinf_reader.template_xlsx()))
        sheet = book.active
        sheet.delete_rows(2)
        sheet.append(["381", "098.810.444-05", "ABIMAEL", "10002", "300,00", None, "10/11/2026", "449", "9", "9"])
        sheet.append([None, None, None, None, None])
        buffer = io.BytesIO()
        book.save(buffer)
        row, = reinf_reader.read_events("modelo.xlsx", buffer.getvalue())["rows"]
        self.assertEqual((row["code"], row["doc"], row["gross"], row["date"], row["commitment"]),
                         ("381", "09881044405", 300.0, "2026-11-10", "449"))
        csv_text = "Cod;Vlr. Bruto;Nome\n381;1.300,00;X\nTOTAL;1.300,00;\n".encode("cp1252")
        rows = reinf_reader.read_events("grade.csv", csv_text)["rows"]
        self.assertEqual([(r["code"], r["gross"]) for r in rows], [("381", 1300.0)])

    def test_sheet_without_header(self):
        with self.assertRaisesRegex(reinf_reader.Unreadable, "cabeçalho"):
            reinf_reader.read_events("x.csv", b"a;b\n1;2\n")


if __name__ == "__main__":
    unittest.main()
