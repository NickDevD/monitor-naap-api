import ipaddress
import logging
import os
import re
import secrets
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import access, accounts

router = APIRouter()
log = logging.getLogger("naap.auth")
SESSION_SECONDS = 8 * 60 * 60
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
failed_attempts: dict[str, tuple[float, int]] = {}
login_lock = Lock()
# Limite por endereço (contra password spraying: muitos usuários, uma senha cada). Conta só senhas erradas, numa
# janela deslizante; com o endereço bloqueado nem a senha certa entra até a janela passar. Pelo túnel o endereço
# vem do Cloudflare (Cf-Connecting-IP). Conexão de endereço interno (SSH, porta do Docker, proxy local) é de todo
# mundo ao mesmo tempo: nela vale só o limite por usuário, para um atacante não trancar a entrada de todos.
IP_FAILURES = int(os.environ.get("NAAP_LOGIN_IP_FAILURES", "20"))
IP_WINDOW = 10 * 60
ip_failures: dict[str, list[float]] = {}
ip_lock = Lock()
# Na fila do hash de senha cada endereço ocupa no máximo 2 vagas: uma enxurrada vinda de poucos endereços não
# empurra para fora quem está entrando de outro lugar.
IP_IN_FLIGHT = 2
in_flight: dict[str, int] = {}


def normalize_origin(value: str, name: str = "NAAP_PUBLIC_ORIGIN") -> str:
    if not value:
        return ""
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", value):
        raise ValueError(f"{name} deve ser uma origem HTTPS sem caminho.")
    url = urlsplit(value)
    port = url.port
    return f"https://{url.hostname}" + (f":{port}" if port is not None and port != 443 else "")


PUBLIC_ORIGIN = normalize_origin(os.environ.get("NAAP_PUBLIC_ORIGIN", ""))
LOCAL_ADMIN_DEMO = os.environ.get("NAAP_LOCAL_ADMIN_DEMO") == "1" and not PUBLIC_ORIGIN
SECURE_COOKIE = bool(PUBLIC_ORIGIN)
COOKIE = "__Host-naap_session" if SECURE_COOKIE else "naap_session"
GENERAL_COOKIE = "naap_general_session"
# Endereço HTTPS extra de uma instalação privada (ex.: Cloudflare Tunnel na homologação).
# Por ele entram contadores; administrador geral e Gestão só com Cloudflare Access validado (access.py),
# senão continuam restritos ao acesso local/SSH.
TUNNEL_ORIGIN = "" if PUBLIC_ORIGIN else normalize_origin(os.environ.get("NAAP_TUNNEL_ORIGIN", ""), "NAAP_TUNNEL_ORIGIN")
TUNNEL_HOST = urlsplit(TUNNEL_ORIGIN).hostname if TUNNEL_ORIGIN else None
LINK_ORIGIN = PUBLIC_ORIGIN or TUNNEL_ORIGIN


def allowed_hosts() -> list[str]:
    public = PUBLIC_ORIGIN or TUNNEL_ORIGIN
    return LOCAL_HOSTS + ([urlsplit(public).hostname] if public else [])


def via_tunnel(request: Request) -> bool:
    return TUNNEL_HOST is not None and request.url.hostname == TUNNEL_HOST


ADMIN_BLOCKED = ("O acesso de administração não está liberado para você neste endereço. "
                 "Entre em contato com o administrador do sistema.")


def general_allowed(request: Request) -> bool:
    if PUBLIC_ORIGIN:
        return False
    return not via_tunnel(request) or access.tunnel_admin(request) is not None


def require_local_access(request: Request):
    if not general_allowed(request):
        raise HTTPException(404, "Not Found")


def secure_cookie(request: Request) -> bool:
    return SECURE_COOKIE or via_tunnel(request)


def require_origin(request: Request, *, required: bool = False):
    expected = PUBLIC_ORIGIN or (TUNNEL_ORIGIN if via_tunnel(request) else f"http://{request.headers['host']}")
    origin = request.headers.get("origin")
    if origin != expected and (required or origin is not None):
        raise HTTPException(403, "Origem da solicitação inválida.")


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=128)


def read_token(request: Request, cookie: str = COOKIE) -> str | None:
    token = request.cookies.get(cookie, "")
    return accounts.session_digest(token) if TOKEN_PATTERN.fullmatch(token) else None


@dataclass(frozen=True)
class Session:
    digest: str
    general: bool = False
    temporary: bool = False
    team_lead: bool = False
    password_pending: bool = False

    @property
    def browser_id(self) -> str:
        return accounts.session_digest("browser-view:" + self.digest)


def ordinary_scope(db, digest):
    return db.execute(
        """
        SELECT c.tenant_id, c.account_id, c.temporary_admin_until IS NOT NULL, c.team_lead,
               c.must_change_password
        FROM naap_auth.session AS s JOIN naap_auth.credential AS c USING (username)
        WHERE s.token_digest = %s AND s.expires_at > CURRENT_TIMESTAMP AND c.enabled
          AND (c.temporary_admin_until IS NULL OR c.temporary_admin_until > clock_timestamp())
        """,
        (digest,),
    ).fetchone()


def general_profile(digest):
    with accounts.connect_general_admin() as db:
        return db.execute("SELECT naap_auth.general_admin_profile(%s)", (digest,)).fetchone()[0]


def active_session(request: Request) -> Session | None:
    general_digest = read_token(request, GENERAL_COOKIE) if general_allowed(request) else None
    if general_digest and general_profile(general_digest):
        return Session(general_digest, general=True)
    digest = read_token(request)
    if digest:
        with accounts.connect_api() as db:
            scope = ordinary_scope(db, digest)
        if scope:
            return Session(digest, temporary=LOCAL_ADMIN_DEMO and scope[2], team_lead=scope[3], password_pending=scope[4])
    return None


# Rotas que a conta com senha provisória ainda usa: conferir a sessão, trocar a senha e sair.
# /api/minhas-carteiras não passa por aqui (lê o escopo direto e avisa a tela com must_change_password).
PASSWORD_PENDING_ROUTES = {("GET", "/api/sessao"), ("DELETE", "/api/sessao"), ("POST", "/api/perfil/senha")}


def require_session(request: Request) -> Session:
    session = active_session(request)
    if session is None:
        raise HTTPException(401, "Entre na sua conta para acessar o NAAP Monitor.")
    require_browser_session(request, session)
    # Senha provisória de contador e líder: troca obrigatória antes de qualquer outra rota, no servidor e não só
    # na tela (o administrador geral tem a mesma regra em naap_auth.require_general_admin, migração 0038).
    if session.password_pending and (request.method, request.url.path) not in PASSWORD_PENDING_ROUTES:
        raise HTTPException(403, "Crie a sua senha antes de continuar.", headers={"X-NAAP-Password-Change": "1"})
    return session


def require_browser_session(request: Request, session: Session, *, required: bool = False):
    view = request.headers.get("x-naap-session")
    if (required or view is not None) and view != session.browser_id:
        raise HTTPException(409, "A sessão desta página mudou. Abra seu perfil novamente.",
                            headers={"X-NAAP-Session-Changed": "1"})


@router.get("/api/sessao")
def check_session(request: Request):
    session = require_session(request)
    return {"id": session.browser_id}


def record_login(request: Request, username: str, outcome: str):
    """Grava a tentativa de entrada para a central técnica (migração 0038). Nunca impede o login."""
    tunnel = via_tunnel(request)
    address = request.headers.get("cf-connecting-ip") if tunnel else (request.client.host if request.client else None)
    try:
        with accounts.connect_api() as db:
            db.execute("SELECT naap_auth.login_record(%s, %s, %s, %s)",
                       (username, outcome, "tunel" if tunnel else "local", address))
    except psycopg.Error:
        log.warning("Não foi possível registrar a tentativa de entrada.")


def client_address(request: Request) -> str | None:
    if via_tunnel(request):
        return request.headers.get("cf-connecting-ip") or "tunel"
    try:
        address = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return None
    return None if address.is_private or address.is_loopback else str(address)


def address_blocked(address: str) -> bool:
    cutoff = monotonic() - IP_WINDOW
    with ip_lock:
        recent = [moment for moment in ip_failures.get(address, ()) if moment > cutoff]
        if recent:
            ip_failures[address] = recent
        else:
            ip_failures.pop(address, None)
        return len(recent) >= IP_FAILURES


def note_address_failure(address: str):
    now = monotonic()
    with ip_lock:
        if len(ip_failures) > 10_000:
            for key in [key for key, moments in ip_failures.items() if moments[-1] <= now - IP_WINDOW]:
                del ip_failures[key]
        moments = ip_failures.setdefault(address, [])
        moments.append(now)
        del moments[:-IP_FAILURES]


@router.post("/api/sessao", status_code=204)
def sign_in(credentials: Credentials, request: Request, response: Response):
    require_origin(request)
    address = client_address(request)
    if address is None:
        return _queued_sign_in(credentials, request, response, address)
    if address_blocked(address):
        raise HTTPException(429, "Muitas tentativas a partir deste endereço. Aguarde alguns minutos.")
    with ip_lock:
        if in_flight.get(address, 0) >= IP_IN_FLIGHT:
            raise HTTPException(429, "Aguarde antes de tentar novamente.")
        in_flight[address] = in_flight.get(address, 0) + 1
    try:
        _queued_sign_in(credentials, request, response, address)
    finally:
        with ip_lock:
            if in_flight[address] <= 1:
                del in_flight[address]
            else:
                in_flight[address] -= 1


def _queued_sign_in(credentials: Credentials, request: Request, response: Response, address: str | None):
    # Espera curta pela vez (o hash de senha é pesado): numa enxurrada quem tem conta ainda entra.
    if not login_lock.acquire(timeout=3):
        raise HTTPException(429, "Aguarde antes de tentar novamente.")
    outcome = None
    try:
        _sign_in(credentials, request, response)
        outcome = "sucesso"
    except HTTPException as exc:
        outcome = {401: "senha_incorreta", 403: "bloqueado", 429: "bloqueado"}.get(exc.status_code)
        if exc.status_code == 401 and address:
            note_address_failure(address)
        raise
    finally:
        login_lock.release()
        if outcome:
            record_login(request, credentials.username.strip().lower(), outcome)


def _sign_in(credentials: Credentials, request: Request, response: Response):
    now = monotonic()
    username = credentials.username.strip().lower()
    expired = [key for key, (started, _) in failed_attempts.items() if started <= now - 60]
    for key in expired:
        del failed_attempts[key]
    first_failure, failures = failed_attempts.get(username, (now, 0))
    if failures >= 5:
        raise HTTPException(429, "Muitas tentativas para este usuário. Aguarde um minuto.")
    with ExitStack() as queries:
        db = queries.enter_context(accounts.connect_api())
        ordinary = db.execute(
            """
            SELECT password_hash FROM naap_auth.credential
            WHERE username = %s AND enabled
              AND (temporary_admin_until IS NULL OR temporary_admin_until > clock_timestamp())
            """,
            (username,),
        ).fetchone()
        admin_db = None
        general_hash = None
        previous_general = read_token(request, GENERAL_COOKIE) if general_allowed(request) else None
        if general_allowed(request) and (not ordinary or previous_general):
            admin_db = queries.enter_context(accounts.connect_general_admin())
            if not ordinary:
                general_hash = admin_db.execute(
                    "SELECT naap_auth.general_admin_password(%s)", (username,)
                ).fetchone()[0]
        if not accounts.verify_password(credentials.password, ordinary[0] if ordinary else general_hash):
            failed_attempts[username] = (first_failure, failures + 1)
            if not ordinary and not PUBLIC_ORIGIN and via_tunnel(request) and not general_allowed(request):
                # Administrador geral pelo endereço público sem e-mail liberado no Access. Só avisa quem acertou a
                # senha, para a resposta não revelar quais usuários são administradores.
                admin_hash = queries.enter_context(accounts.connect_general_admin()).execute(
                    "SELECT naap_auth.general_admin_password(%s)", (username,)
                ).fetchone()[0]
                if admin_hash and accounts.verify_password(credentials.password, admin_hash):
                    raise HTTPException(403, ADMIN_BLOCKED)
            raise HTTPException(401, "Usuário ou senha inválidos.")
        if general_hash:
            ready = admin_db.execute(
                "SELECT naap_auth.general_admin_login_ready(%s, %s)", (username, general_hash),
            ).fetchone()[0]
        else:
            ready = db.execute(
                "SELECT naap_auth.ordinary_login_ready(%s, %s)", (username, ordinary[0]),
            ).fetchone()[0]
        if not ready:
            raise HTTPException(401, "Usuário ou senha inválidos.")
        failed_attempts.pop(username, None)
        previous = read_token(request)
        if previous:
            db.execute("DELETE FROM naap_auth.session WHERE token_digest = %s", (previous,))
        if previous_general:
            admin_db.execute("DELETE FROM naap_auth.general_session WHERE token_digest = %s", (previous_general,))
        token = secrets.token_urlsafe(32)
        session_db = admin_db if general_hash else db
        table = "naap_auth.general_session" if general_hash else "naap_auth.session"
        session_db.execute(f"DELETE FROM {table} WHERE expires_at <= CURRENT_TIMESTAMP")
        session_db.execute(
            f"INSERT INTO {table} (token_digest, username, expires_at) "
            "VALUES (%s, %s, CURRENT_TIMESTAMP + %s * INTERVAL '1 second')",
            (accounts.session_digest(token), username, SESSION_SECONDS),
        )
    active_cookie = GENERAL_COOKIE if general_hash else COOKIE
    inactive_cookie = COOKIE if general_hash else GENERAL_COOKIE
    if inactive_cookie in request.cookies:
        response.delete_cookie(inactive_cookie, path="/", secure=secure_cookie(request), httponly=True, samesite="lax")
    response.set_cookie(active_cookie, token, max_age=SESSION_SECONDS, httponly=True,
                        samesite="lax", secure=secure_cookie(request), path="/")


@router.delete("/api/sessao", status_code=204)
def sign_out(request: Request, response: Response):
    require_origin(request)
    if "x-naap-session" in request.headers:
        require_session(request)
    digest = read_token(request)
    if digest:
        with accounts.connect_api() as db:
            db.execute("DELETE FROM naap_auth.session WHERE token_digest = %s", (digest,))
    response.delete_cookie(COOKIE, path="/", secure=secure_cookie(request), httponly=True, samesite="lax")
    general_digest = read_token(request, GENERAL_COOKIE) if general_allowed(request) else None
    if general_digest:
        with accounts.connect_general_admin() as db:
            db.execute("DELETE FROM naap_auth.general_session WHERE token_digest = %s", (general_digest,))
    if GENERAL_COOKIE in request.cookies:
        response.delete_cookie(GENERAL_COOKIE, path="/", httponly=True, samesite="lax")


@router.get("/api/minhas-carteiras")
def portfolios(request: Request):
    general_digest = read_token(request, GENERAL_COOKIE) if general_allowed(request) else None
    if general_digest:
        profile = general_profile(general_digest)
        if profile:
            require_browser_session(request, Session(general_digest, general=True))
            result = {"account": profile, "group": "Administração geral", "municipalities": [], "general_admin": True}
            with accounts.connect_general_admin() as db:
                # Senha provisória (cadastro ou redefinição por outro administrador): troca obrigatória antes de usar.
                if db.execute("SELECT naap_auth.general_admin_password_pending(%s)", (general_digest,)).fetchone()[0]:
                    result["must_change_password"] = True
            return result
    digest = read_token(request)
    if not digest:
        raise HTTPException(401, "Entre para consultar suas carteiras.")
    with accounts.connect_api() as db:
        scope = ordinary_scope(db, digest)
        if not scope:
            raise HTTPException(401, "Sua sessão encerrou. Entre novamente.")
        require_browser_session(request, Session(digest))
        tenant, account, temporary_admin, team_lead, must_change_password = scope
        # Perfil efetivo e funções liberadas (padrão do perfil + exceções da pessoa, migração 0029).
        access = db.execute("SELECT naap_auth.member_access(%s)", (digest,)).fetchone()[0]
        db.execute("SET LOCAL ROLE naap_portfolio_runtime")
        db.execute("SELECT set_config('naap.tenant_id', %s, true)", (str(tenant),))
        profile = db.execute(
            """
            SELECT a.display_name, t.name FROM naap_portfolio.account AS a
            JOIN naap_portfolio.tenant AS t USING (tenant_id)
            WHERE a.tenant_id = %s AND a.account_id = %s
            """,
            (tenant, account),
        ).fetchone()
        if not profile:
            raise HTTPException(401, "Sua conta não está disponível.")
        rows = db.execute(
            """
            SELECT m.ibge_code, m.name, o.cnpj, o.name, o.monitoring_enabled,
                   EXISTS (SELECT 1 FROM naap_portfolio.assignment AS a
                           WHERE a.tenant_id = m.tenant_id AND a.municipality_code = m.ibge_code
                             AND a.account_id = %s AND a.revoked_at IS NULL AND a.cnpj IS NULL)
            FROM naap_portfolio.municipality AS m
            LEFT JOIN naap_portfolio.organization AS o
              ON o.tenant_id = m.tenant_id AND o.municipality_code = m.ibge_code AND o.archived_at IS NULL
             AND EXISTS (
                 SELECT 1 FROM naap_portfolio.assignment AS a
                 WHERE a.tenant_id = m.tenant_id AND a.municipality_code = m.ibge_code
                   AND a.account_id = %s AND a.revoked_at IS NULL
                   AND (a.cnpj IS NULL OR a.cnpj = o.cnpj)
             )
            WHERE m.tenant_id = %s AND EXISTS (
                SELECT 1 FROM naap_portfolio.assignment AS a
                WHERE a.tenant_id = m.tenant_id AND a.municipality_code = m.ibge_code
                  AND a.account_id = %s AND a.revoked_at IS NULL
            )
            ORDER BY m.name, m.ibge_code, o.name, o.cnpj
            """,
            (account, account, tenant, account),
        ).fetchall()
    cities = {}
    for code, city, cnpj, entity, enabled, municipal_scope in rows:
        municipality = cities.setdefault(code, {"code": code, "name": city, "entities": [],
                                                "municipal_scope": municipal_scope})
        if cnpj:
            municipality["entities"].append(
                {"cnpj": cnpj, "name": entity, "monitoring_enabled": enabled}
            )
    result = {"account": profile[0], "group": profile[1], "municipalities": list(cities.values()),
              "profile": access["profile"], "features": access["features"]}
    if LOCAL_ADMIN_DEMO and temporary_admin:
        result["temporary_admin"] = True
    if team_lead:
        result["team_lead"] = True
    if must_change_password:
        result["must_change_password"] = True
    return result


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/api/perfil/senha", status_code=204)
def change_password(change: PasswordChange, request: Request):
    require_origin(request, required=True)
    session = require_session(request)
    require_browser_session(request, session, required=True)
    if session.general and not general_allowed(request):
        raise HTTPException(403, "Esta conta não pode trocar a senha por aqui.")
    if change.new_password == change.current_password:
        raise HTTPException(422, "A nova senha precisa ser diferente da atual.")
    if not login_lock.acquire(blocking=False):
        raise HTTPException(429, "Aguarde um momento e tente novamente.")
    try:
        connect = accounts.connect_general_admin if session.general else accounts.connect_api
        with connect() as db:
            if session.general:
                row = db.execute("SELECT * FROM naap_auth.general_admin_own_credential(%s)", (session.digest,)).fetchone()
            else:
                row = db.execute(
                    """
                    SELECT c.username, c.password_hash
                    FROM naap_auth.session AS s JOIN naap_auth.credential AS c USING (username)
                    WHERE s.token_digest = %s AND s.expires_at > CURRENT_TIMESTAMP AND c.enabled
                      AND c.temporary_admin_until IS NULL AND c.must_change_password
                    """,
                    (session.digest,),
                ).fetchone()
            if not row and not session.general:
                # Contador e líder só trocam a senha provisória exigida pela administração.
                raise HTTPException(403, "A senha é definida pela administração. Peça a troca ao administrador.")
            if not row:
                raise HTTPException(403, "Esta conta não pode trocar a senha por aqui.")
            username, stored = row
            now = monotonic()
            first_failure, failures = failed_attempts.get(username, (now, 0))
            if failures >= 5 and first_failure > now - 60:
                raise HTTPException(429, "Muitas tentativas. Aguarde um minuto.")
            if not accounts.verify_password(change.current_password, stored):
                failed_attempts[username] = (first_failure if failures else now, failures + 1)
                raise HTTPException(403, "A senha atual não confere.")
            failed_attempts.pop(username, None)
            function = "general_admin_change_own_password" if session.general else "change_own_password"
            db.execute(f"SELECT naap_auth.{function}(%s, %s, %s)",
                       (session.digest, stored, accounts.hash_password(change.new_password)))
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "Esta conta não pode trocar a senha por aqui.") from exc
    except psycopg.errors.SerializationFailure as exc:
        raise HTTPException(409, "A senha mudou em outra sessão. Entre novamente.") from exc
    finally:
        login_lock.release()


@router.get("/api/perfil/equipe")
def team(request: Request):
    session = require_session(request)
    require_browser_session(request, session, required=True)
    if not session.team_lead:
        raise HTTPException(403, "Esta visão pertence à liderança do grupo.")
    try:
        with accounts.connect_api() as db:
            return db.execute("SELECT naap_auth.team_directory(%s)", (session.digest,)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "Esta visão pertence à liderança do grupo.") from exc
