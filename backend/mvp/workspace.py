"""Avisos, solicitações entre contadores, carteira gerida pelo contador, relatórios e ferramentas."""

from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import accounts, auth, permissions, validation

router = APIRouter(prefix="/api")
Session = Annotated[auth.Session, Depends(auth.require_session)]
RequestsSession = Annotated[auth.Session, Depends(permissions.require_feature("solicitacoes"))]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=140)]
Optional140 = Annotated[str, StringConstraints(strip_whitespace=True, max_length=140)]
Long = Annotated[str, StringConstraints(max_length=2000)]
IBGE = Annotated[str, StringConstraints(pattern=r"^[0-9]{7}$")]
CNPJ = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}[0-9]{2}$")]
TOOLS = ("consulta-pncp", "prazos-licitacao", "limites-dispensa", "indices-constitucionais",
         "validador-cnpj", "reajuste-contratual", "analise-balancos",
         "notas-explicativas", "conciliacao-reinf")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoticeIn(Strict):
    kind: Literal["licitacao", "prazo", "servico", "geral", "manutencao", "indisponibilidade", "novidade", "atualizacao",
                  "ferramenta"]
    severity: Literal["info", "atencao", "critico"] = "info"
    title: Short
    body: Long = ""
    client: Optional140 = ""
    link: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500,
                                           pattern=r"^(https://\S{3,500})?$")] = ""
    due_on: date | None = None
    group_id: UUID | None = None


# Comunicados do sistema: só a administração geral publica (e ela publica só estes, migração 0038).
SYSTEM_KINDS = {"manutencao", "indisponibilidade", "novidade", "atualizacao", "ferramenta"}


class RequestIn(Strict):
    target: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=64)]
    subject: Short
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    client: Optional140 = ""


class AnswerIn(Strict):
    decision: Literal["answered", "declined"]
    reply: Long = ""


class ClientIn(Strict):
    ibge: IBGE
    city: Optional140 = ""
    cnpj: CNPJ | None = None
    entity: Optional140 = ""


class ClientRef(Strict):
    ibge: IBGE
    cnpj: CNPJ | None = None


class ToolIn(Strict):
    enabled: bool


def call(connection, sql: str, *params):
    try:
        with connection() as db:
            return db.execute(sql, params).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "Seu perfil não permite esta operação.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "O registro não está disponível para a sua conta.") from exc
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(409, "Este registro já existe.") from exc
    except psycopg.errors.ObjectNotInPrerequisiteState as exc:
        raise HTTPException(409, "Este cliente foi arquivado pela Gestão. Peça à administração para reativá-lo.") from exc
    except (psycopg.errors.CheckViolation, psycopg.errors.InvalidParameterValue,
            psycopg.errors.NotNullViolation) as exc:
        raise HTTPException(422, "Revise os campos informados.") from exc


def member(session: auth.Session):
    if session.general or session.temporary:
        raise HTTPException(403, "Esta área pertence às contas de contador e liderança.")


def general(session: auth.Session):
    if not session.general:
        raise HTTPException(403, "Esta área pertence à administração geral.")


def writing(request: Request, session: auth.Session):
    auth.require_origin(request, required=True)
    auth.require_browser_session(request, session, required=True)


@router.get("/avisos")
def notices(session: Session):
    if session.general:
        return call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_notices(%s)", session.digest)
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.member_notices(%s)", session.digest)


@router.post("/avisos", status_code=201)
def create_notice(payload: NoticeIn, session: Session, request: Request):
    writing(request, session)
    data = Jsonb(payload.model_dump(mode="json", exclude={"group_id"}))
    if session.general:
        if payload.kind not in SYSTEM_KINDS:
            raise HTTPException(422, "A administração publica só comunicados do sistema: manutenção, indisponibilidade, "
                                     "novidade, atualização ou ferramentas.")
        return call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_notice_create(%s, %s, %s)",
                    session.digest, payload.group_id, data)
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.member_notice_create(%s, %s)", session.digest, data)


@router.delete("/avisos/{notice}", status_code=204)
def archive_notice(notice: UUID, session: Session, request: Request):
    writing(request, session)
    if session.general:
        call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_notice_archive(%s, %s)::text",
             session.digest, notice)
    else:
        member(session)
        call(accounts.connect_api, "SELECT naap_auth.member_notice_archive(%s, %s)::text", session.digest, notice)
    return Response(status_code=204)


@router.get("/pessoas")
def people(session: Session):
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.member_people(%s)", session.digest)


@router.get("/solicitacoes")
def requests(session: RequestsSession):
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.member_requests(%s)", session.digest)


@router.post("/solicitacoes", status_code=201)
def create_request(payload: RequestIn, session: RequestsSession, request: Request):
    writing(request, session)
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.member_request_create(%s, %s)",
                session.digest, Jsonb(payload.model_dump()))


@router.post("/solicitacoes/{target}/resposta")
def answer_request(target: UUID, payload: AnswerIn, session: RequestsSession, request: Request):
    writing(request, session)
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.member_request_answer(%s, %s, %s, %s)",
                session.digest, target, payload.decision, payload.reply)


@router.post("/minhas-carteiras/clientes", status_code=204)
def add_client(payload: ClientIn, session: Session, request: Request):
    writing(request, session)
    member(session)
    data = payload.model_dump()
    # Município e sede do CNPJ conferidos nas fontes oficiais: nome e código nunca ficam trocados.
    data["city"] = validation.municipality(payload.ibge)[0]
    if payload.cnpj:
        official = validation.verify_entity(payload.cnpj, payload.ibge)
        data["entity"] = payload.entity or official["name"][:140]
    call(accounts.connect_api, "SELECT naap_auth.member_add_client(%s, %s)::text",
         session.digest, Jsonb(data))
    return Response(status_code=204)


@router.post("/minhas-carteiras/clientes/remover", status_code=204)
def release_client(payload: ClientRef, session: Session, request: Request):
    writing(request, session)
    member(session)
    call(accounts.connect_api, "SELECT naap_auth.member_release_client(%s, %s, %s)::text",
         session.digest, payload.ibge, payload.cnpj)
    return Response(status_code=204)


@router.get("/perfil/equipe/relatorio")
def team_report(session: Session):
    member(session)
    return call(accounts.connect_api, "SELECT naap_auth.team_report(%s)", session.digest)


@router.get("/ferramentas")
def tools(session: Session):
    if session.general:
        return call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_tools(%s)", session.digest)
    return call(accounts.connect_api, "SELECT naap_auth.member_tools(%s)", session.digest)


@router.put("/ferramentas/{tool}", status_code=204)
def set_tool(tool: Literal[TOOLS], payload: ToolIn, session: Session, request: Request):
    writing(request, session)
    general(session)
    call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_tool_set(%s, %s, %s)::text",
         session.digest, tool, payload.enabled)
    return Response(status_code=204)


@router.get("/gestao/visao-geral")
def overview(session: Session):
    general(session)
    return call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_overview(%s)", session.digest)


ACTIVITY_PERIODS = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30), "90d": timedelta(days=90)}


@router.get("/gestao/atividade")
def activity(session: Session, antes: datetime | None = None, grupo: UUID | None = None,
             limite: int = Query(50, ge=1, le=200),
             pessoa: str = Query("", max_length=64, pattern=r"^[a-z0-9._-]*$"),
             assunto: Literal["", "carteira", "balancos", "notas", "avisos", "solicitacoes", "rotinas", "sugestoes",
                              "conta", "outros"] = "",
             busca: str = Query("", max_length=100), periodo: Literal["", "24h", "7d", "30d", "90d"] = ""):
    """Ações de contadores, líderes e diretores (sem a administração), do mais recente ao mais antigo, com filtros.
    A primeira página traz o resumo do recorte: pessoas com quantidade de ações e contagem por assunto (migração 0045)."""
    general(session)
    filters = {"group": str(grupo) if grupo else "", "user": pessoa, "area": assunto, "q": busca.strip()}
    if periodo:
        filters["since"] = (datetime.now(timezone.utc) - ACTIVITY_PERIODS[periodo]).isoformat()
    return call(accounts.connect_general_admin, "SELECT naap_auth.general_admin_activity_search(%s, %s, %s, %s)",
                session.digest, antes, limite, Jsonb(filters))
