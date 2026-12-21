"""Conciliação EFD-Reinf R-4010 x empenhos pagos (Produção contábil > Conciliação Reinf).

O contador abre a conferência de um cliente da carteira numa competência, envia o relatório de empenhos pagos (PDF do
sistema contábil) e os eventos R-4010 (XML, .zip com XML ou planilha no modelo). A API lê cada arquivo na hora
(reinf_reader), guarda só os lançamentos lidos e recalcula a conferência (reinf_rules) a cada leitura, sem IA e sem
alterar nada na origem. Tudo passa por funções SECURITY DEFINER (infrastructure/auth/reinf_check.sql), que limitam
cada conferência a quem a criou.
"""
from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from . import accounts, auth, reinf_reader, reinf_rules

router = APIRouter(prefix="/api/reinf")
Session = Annotated[auth.Session, Depends(auth.require_session)]
MAX_FILE = 20 * 1024 * 1024
Element = Annotated[str, StringConstraints(pattern=r"^[0-9]{2}$")]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpenIn(Strict):
    ibge: Annotated[str, StringConstraints(pattern=r"^[0-9]{7}$")]
    cnpj: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}[0-9]{2}$")] | None = None
    year: int = Field(ge=2018, le=2100)
    month: int = Field(ge=1, le=12)


class ElementsIn(Strict):
    elements: list[Element] = Field(max_length=99)


class JustificationIn(Strict):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]


def member(session: auth.Session):
    if session.general or session.temporary:
        raise HTTPException(403, "A conciliação da Reinf é feita nas contas de contador e liderança.")


def writing(request: Request, session: auth.Session):
    auth.require_origin(request, required=True)
    auth.require_browser_session(request, session, required=True)
    member(session)


def call(sql: str, *params):
    try:
        with accounts.connect_api() as db:
            return db.execute(sql, params).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "Sua sessão encerrou ou seu perfil não permite esta operação.") from exc
    except psycopg.errors.LockNotAvailable as exc:
        raise HTTPException(403, "A conciliação da Reinf não está liberada para o seu perfil. Peça à administração.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "Esta conferência ou cliente não está disponível na sua carteira.") from exc
    except psycopg.errors.ProgramLimitExceeded as exc:
        raise HTTPException(429, "Limite de 500 conferências guardadas. Exclua as antigas para abrir novas.") from exc
    except psycopg.errors.CheckViolation as exc:
        raise HTTPException(422, "Revise os campos informados.") from exc


def present(item: dict) -> dict:
    """Conferência completa para a tela: resultado recalculado, avisos e o resumo de cada arquivo (sem as linhas)."""
    ledger, events = item.get("ledger"), item.get("events")
    result = reinf_rules.reconcile(ledger, events, item["elements"], item.get("justifications"))
    available = []
    if ledger:
        for element in ledger["elements"]:
            available.append({**element, "suppliers": sum(1 for r in ledger["rows"] if r["element"] == element["code"])})
    return {
        **{key: item[key] for key in ("id", "municipality", "cnpj", "client", "period", "elements", "ledger_file",
                                      "ledger_at", "events_file", "events_at", "created_at", "updated_at")},
        "ledger_info": {key: ledger.get(key) for key in ("entity", "cnpj", "start", "end", "total")} | {
            "rows": len(ledger["rows"]), "elements": available} if ledger else None,
        "events_info": {"kind": events.get("kind"), "periods": events.get("periods"), "rows": len(events["rows"]),
                        "contributors": events.get("contributors")} if events else None,
        "warnings": reinf_rules.header_warnings(ledger, events, item.get("cnpj")),
        "result": result,
    }


def summary(item: dict, **changes) -> dict:
    state = {**item, **changes}
    return reinf_rules.reconcile(state.get("ledger"), state.get("events"), state["elements"],
                                 state.get("justifications"))["summary"] | {
        "ready": bool(state.get("ledger") and state.get("events"))}


@router.get("")
def list_checks(session: Session):
    member(session)
    return {"checks": call("SELECT naap_auth.reinf_list(%s)", session.digest)}


@router.post("", status_code=201)
def open_check(payload: OpenIn, session: Session, request: Request):
    writing(request, session)
    period = date(payload.year, payload.month, 1)
    if period > date.today().replace(day=1):
        raise HTTPException(422, "A competência não pode ser futura.")
    return call("SELECT naap_auth.reinf_open(%s, %s, %s, %s)", session.digest, payload.ibge, payload.cnpj, period)


@router.get("/modelo.xlsx")
def template(session: Session):
    member(session)
    return Response(reinf_reader.template_xlsx(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="modelo-eventos-r4010.xlsx"'})


@router.get("/{check}")
def read_check(check: UUID, session: Session):
    member(session)
    return present(call("SELECT naap_auth.reinf_get(%s, %s)", session.digest, check))


async def body_of(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FILE:
            raise HTTPException(413, "O arquivo pode ter até 20 MB.")
    if not body:
        raise HTTPException(422, "O arquivo está vazio.")
    return bytes(body)


def month_of(item: dict) -> str:
    return str(item["period"])[:7]


@router.post("/{check}/contabil")
async def upload_ledger(check: UUID, request: Request, session: Session,
                        nome: Annotated[str, Query(min_length=1, max_length=200)]):
    writing(request, session)
    content = await body_of(request)
    if not content.startswith(b"%PDF-"):
        raise HTTPException(415, "Envie o relatório de empenhos pagos em PDF, como sai do sistema contábil.")
    item = await run_in_threadpool(call, "SELECT naap_auth.reinf_get(%s, %s)", session.digest, check)
    try:
        ledger = await run_in_threadpool(reinf_reader.read_ledger, content)
    except reinf_reader.Unreadable as exc:
        raise HTTPException(422, str(exc)) from exc
    if ledger.get("start") and ledger.get("end"):
        if ledger["start"][:7] != month_of(item) or ledger["end"][:7] != month_of(item):
            raise HTTPException(422, f"O relatório é de {ledger['start'][8:10]}/{ledger['start'][5:7]}/{ledger['start'][:4]} a "
                                     f"{ledger['end'][8:10]}/{ledger['end'][5:7]}/{ledger['end'][:4]}, fora da competência "
                                     f"{month_of(item)[5:]}/{month_of(item)[:4]} desta conferência.")
    name = nome.strip().replace("\x00", "")
    item = await run_in_threadpool(call, "SELECT naap_auth.reinf_source(%s, %s, %s, %s, %s, %s)", session.digest, check,
                                   "contabil", Jsonb(ledger), name, Jsonb(summary(item, ledger=ledger)))
    return present(item)


@router.post("/{check}/reinf")
async def upload_events(check: UUID, request: Request, session: Session,
                        nome: Annotated[str, Query(min_length=1, max_length=200)]):
    writing(request, session)
    content = await body_of(request)
    name = nome.strip().replace("\x00", "")
    item = await run_in_threadpool(call, "SELECT naap_auth.reinf_get(%s, %s)", session.digest, check)
    try:
        events = await run_in_threadpool(reinf_reader.read_events, name, content)
    except reinf_reader.Unreadable as exc:
        raise HTTPException(422, str(exc)) from exc
    other = [period for period in events.get("periods") or [] if period != month_of(item)]
    if other:
        raise HTTPException(422, f"Os eventos são do período de apuração {', '.join(other)}, fora da competência "
                                 f"{month_of(item)} desta conferência.")
    item = await run_in_threadpool(call, "SELECT naap_auth.reinf_source(%s, %s, %s, %s, %s, %s)", session.digest, check,
                                   "reinf", Jsonb(events), name, Jsonb(summary(item, events=events)))
    return present(item)


@router.put("/{check}/elementos")
def save_elements(check: UUID, payload: ElementsIn, session: Session, request: Request):
    writing(request, session)
    item = call("SELECT naap_auth.reinf_get(%s, %s)", session.digest, check)
    elements = sorted(set(payload.elements))
    item = call("SELECT naap_auth.reinf_settings(%s, %s, %s, NULL, %s)", session.digest, check, elements,
                Jsonb(summary(item, elements=elements)))
    return present(item)


@router.put("/{check}/justificativas/{key}")
def justify(check: UUID, key: Annotated[str, StringConstraints(max_length=80, pattern=r"^[cdnp]:.+$")],
            payload: JustificationIn, session: Session, request: Request):
    writing(request, session)
    item = call("SELECT naap_auth.reinf_get(%s, %s)", session.digest, check)
    notes = dict(item.get("justifications") or {})
    if key not in notes and len(notes) >= 2000:
        raise HTTPException(429, "Justificativas demais nesta conferência.")
    notes[key] = {"text": payload.text.replace("\x00", ""), "at": date.today().isoformat()}
    item = call("SELECT naap_auth.reinf_settings(%s, %s, NULL, %s, %s)", session.digest, check, Jsonb(notes),
                Jsonb(summary(item, justifications=notes)))
    return present(item)


@router.delete("/{check}/justificativas/{key}")
def unjustify(check: UUID, key: Annotated[str, StringConstraints(max_length=80)], session: Session, request: Request):
    writing(request, session)
    item = call("SELECT naap_auth.reinf_get(%s, %s)", session.digest, check)
    notes = {k: v for k, v in (item.get("justifications") or {}).items() if k != key}
    item = call("SELECT naap_auth.reinf_settings(%s, %s, NULL, %s, %s)", session.digest, check, Jsonb(notes),
                Jsonb(summary(item, justifications=notes)))
    return present(item)


@router.get("/{check}/planilha")
def export(check: UUID, session: Session):
    member(session)
    item = call("SELECT naap_auth.reinf_get(%s, %s)", session.digest, check)
    result = reinf_rules.reconcile(item.get("ledger"), item.get("events"), item["elements"], item.get("justifications"))
    if not result["ready"]:
        raise HTTPException(409, "Envie os dois arquivos antes de baixar a conferência.")
    slug = reinf_reader.norm(item["client"]).lower().replace(" ", "-")[:60].strip("-")
    name = f"conciliacao-reinf-{slug}-{str(item['period'])[:7]}.xlsx"
    return Response(reinf_rules.to_xlsx(item, result), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.delete("/{check}", status_code=204)
def delete_check(check: UUID, session: Session, request: Request):
    writing(request, session)
    call("SELECT naap_auth.reinf_delete(%s, %s)::text", session.digest, check)
    return Response(status_code=204)
