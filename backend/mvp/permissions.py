"""Perfis de acesso e permissões por função (migração 0029).

Regra (naap_auth.feature_allowed): chave geral da ferramenta E (exceção da pessoa OU padrão do perfil).
Contas operacionais têm um perfil efetivo: contador, lider ou diretor-financeiro. A administração geral
edita os padrões de cada perfil e abre exceções por pessoa em Gestão > Perfis e permissões.
"""

from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from . import accounts, auth
from .general_admin import session_digest, validate_write_origin

FUNCTIONS = ("consulta-pncp", "analise-balancos", "notas-explicativas", "conciliacao-reinf", "rotinas",
             "solicitacoes", "prazos-licitacao", "limites-dispensa", "reajuste-contratual",
             "indices-constitucionais", "validador-cnpj", "organograma", "situacao-fiscal")
# Notificações controladas (catálogo naap_auth.notification_type, migração 0034), na ordem do catálogo.
NOTIFICATIONS = ("notif-licitacao-nova", "notif-licitacao-alteracao", "notif-licitacao-prazo", "notif-contrato",
                 "notif-solicitacao", "notif-rotina", "notif-aviso-equipe", "notif-situacao-fiscal")
FEATURES = FUNCTIONS + NOTIFICATIONS
Feature = Literal[FEATURES]
Profile = Literal["contador", "lider", "diretor-financeiro"]

admin_router = APIRouter(prefix="/api/gestao/permissoes")


def allowed(session: auth.Session, feature: str) -> bool:
    if session.general:
        return True  # A administração testa e configura todas as funções.
    with accounts.connect_api() as db:
        return db.execute("SELECT naap_auth.session_feature_allowed(%s, %s)", (session.digest, feature)).fetchone()[0]


def require_feature(feature: str):
    """Dependência de rota: 403 quando o perfil (ou exceção da pessoa) não libera a função."""
    def dependency(session: Annotated[auth.Session, Depends(auth.require_session)]) -> auth.Session:
        if not allowed(session, feature):
            raise HTTPException(403, "Esta função não está liberada para o seu perfil. Peça à administração.")
        return session
    return dependency


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProfileIn(Strict):
    enabled: bool


class PersonIn(Strict):
    enabled: bool | None  # None volta ao padrão do perfil.


def admin_call(digest: str, sql: str, *params):
    try:
        with accounts.connect_general_admin() as db:
            return db.execute(sql, (digest, *params)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão não permite esta operação.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "Pessoa ou função não encontrada. Atualize a página.") from exc


@admin_router.get("")
def matrix(request: Request):
    return admin_call(session_digest(request), "SELECT naap_auth.general_admin_access_matrix(%s)")


@admin_router.put("/perfis/{profile}/{feature}", status_code=204)
def set_profile_feature(profile: Profile, feature: Feature, payload: ProfileIn, request: Request):
    validate_write_origin(request)
    admin_call(session_digest(request, required=True),
               "SELECT naap_auth.general_admin_profile_feature_set(%s, %s, %s, %s)::text",
               profile, feature, payload.enabled)
    return Response(status_code=204)


@admin_router.put("/pessoas/{username}/{feature}", status_code=204)
def set_person_feature(username: str, feature: Feature, payload: PersonIn, request: Request):
    if not accounts.USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(404, "Pessoa não encontrada.")
    validate_write_origin(request)
    digest = session_digest(request, required=True)
    admin_call(digest, "SELECT naap_auth.general_admin_account_feature_set(%s, %s, %s, %s)::text",
               username, feature, payload.enabled)
    return Response(status_code=204)
