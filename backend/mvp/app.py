import asyncio
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (access, accounts, admin_console, ai_usage, auth, backup, balance, bid_review, client_panel, demo_admin, director, fiscal,
               general_admin, note_templates, notes, notification_preferences, notifier, org_chart, permissions, pncp, portfolio_notes, reinf, routines, storage, suggestions, validation,
               workspace)


class Assets(StaticFiles):
    async def get_response(self, path, scope):
        if Path(path).suffix not in {".css", ".js", ".woff2", ".svg", ".png", ".ico"}:
            raise HTTPException(404)
        response = await super().get_response(path, scope)
        if path.startswith("assets/"):
            # Nomes com hash: o conteúdo nunca muda para o mesmo endereço.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


FRONTEND = Path(os.environ.get("NAAP_FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
SPA_ROUTES = {
    "/", "/carteira", "/licitacoes", "/avisos", "/solicitacoes", "/equipe", "/relatorios", "/ferramentas", "/perfil", "/balancos", "/sugestoes", "/rotinas", "/notas", "/reinf",
    "/gestao", "/gestao/mapa", "/gestao/pessoas", "/gestao/estrutura", "/gestao/atividade", "/gestao/administradores", "/gestao/backup",
    "/gestao/sugestoes", "/gestao/rotinas", "/gestao/ia", "/gestao/permissoes", "/organograma", "/diretoria/prazos",
    "/situacao-fiscal", "/gestao/logs", "/gestao/operacao",
}
# Rotas com parâmetros no caminho (ex.: ficha de pontos de atenção /licitacoes/ficha/CNPJ/ANO/SEQUENCIAL).
SPA_PREFIXES = ("/ferramentas/", "/licitacoes/ficha/", "/balancos/", "/notas/", "/carteira/", "/reinf/")
LEGACY_ROUTES = {"/minhas-carteiras": "/carteira", "/perfil/licitacoes": "/licitacoes", "/perfil/equipe": "/equipe"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Monitor das carteiras e fila de notificações (NAAP_NOTIFIER=0 desliga).
    # Cópia de segurança automática diária (NAAP_BACKUP_SCHEDULER=0 desliga).
    # Fila da análise de balanços com IA (NAAP_BALANCE_WORKER=0 desliga).
    # Situação fiscal dos municípios: CAUC e Siconfi (NAAP_FISCAL_MONITOR=0 desliga).
    tasks = notifier.start() + backup.start() + balance.start() + fiscal.start()
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


MB = 1024 * 1024
# Tamanho máximo do corpo por rota (POST de arquivo); o resto da API recebe só JSON pequeno. Cada rota de envio
# ainda confere o próprio limite (com mensagem amigável): a folga de 64 KB deixa a mensagem dela aparecer primeiro.
UPLOAD_LIMITS = [
    (re.compile(r"/api/gestao/backups/enviar"), 50 * MB),
    (re.compile(r"/api/balancos/[^/]+/arquivos"), 20 * MB),
    (re.compile(r"/api/notas/([^/]+/bf|ler)"), 20 * MB),
    (re.compile(r"/api/notas-modelos"), 5 * MB),
    (re.compile(r"/api/reinf/[^/]+/(contabil|reinf)"), 20 * MB),
    (re.compile(r"/api/sugestoes/[^/]+/arquivos"), 5 * MB),
]
DEFAULT_BODY_LIMIT = 2 * MB
BODY_SLACK = 64 * 1024


class BodyTooLarge(Exception):
    pass


class BodyLimit:
    """Recusa (413) corpo acima do limite da rota, pelo Content-Length ou contando o que chega (envio em partes)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = DEFAULT_BODY_LIMIT
        if scope["method"] == "POST":
            limit = next((size for pattern, size in UPLOAD_LIMITS if pattern.fullmatch(scope["path"])), limit)
        limit += BODY_SLACK
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            return await self.reject(send)
        received, started = 0, False

        async def counted():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge
            return message

        async def tracked(message):
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except BodyTooLarge:
            if not started:
                await self.reject(send)

    @staticmethod
    async def reject(send):
        await JSONResponse({"detail": "A requisição passa do tamanho permitido."}, status_code=413)(
            {"type": "http"}, None, send)


app = FastAPI(title="NAAP Monitor", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=auth.allowed_hosts())
app.add_middleware(BodyLimit)
app.include_router(auth.router)
app.include_router(notification_preferences.router)
app.include_router(portfolio_notes.router)
app.include_router(workspace.router)
app.include_router(validation.router)
app.include_router(balance.router)
app.include_router(notes.router)
app.include_router(note_templates.router)
app.include_router(reinf.router)
app.include_router(bid_review.router)
app.include_router(suggestions.router)
app.include_router(routines.router)
app.include_router(org_chart.router)
app.include_router(director.router)
app.include_router(client_panel.router)
app.include_router(fiscal.router)
if not auth.PUBLIC_ORIGIN:
    app.include_router(general_admin.router, dependencies=[Depends(auth.require_local_access)])
    app.include_router(backup.router, dependencies=[Depends(auth.require_local_access)])
    app.include_router(ai_usage.router, dependencies=[Depends(auth.require_local_access)])
    app.include_router(admin_console.router, dependencies=[Depends(auth.require_local_access)])
    app.include_router(suggestions.admin_router, dependencies=[Depends(auth.require_local_access)])
    app.include_router(routines.admin_router, dependencies=[Depends(auth.require_local_access)])
    app.include_router(permissions.admin_router, dependencies=[Depends(auth.require_local_access)])
if auth.LOCAL_ADMIN_DEMO:
    app.include_router(demo_admin.router, dependencies=[Depends(auth.require_local_access)])
if (FRONTEND / "index.html").is_file():
    app.mount("/static", Assets(directory=FRONTEND), name="static")
fetch_lock = Lock()
Bids = Depends(permissions.require_feature("consulta-pncp"))
documents_lock = Lock()
last_attempt = float("-inf")
last_documents_attempt = float("-inf")


@app.middleware("http")
async def zero_trust(request: Request, call_next):
    # Pelo túnel, com o Access configurado, nada passa sem token válido do Cloudflare Access (access.py).
    if access.CONFIGURED and auth.via_tunnel(request) and await run_in_threadpool(access.tunnel_email, request) is None:
        return PlainTextResponse("Acesso negado: entre pelo Cloudflare Access.", status_code=403)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


@app.exception_handler(psycopg.Error)
async def database_error(_request: Request, _exception: psycopg.Error):
    return JSONResponse({"detail": "O banco local não está disponível."}, status_code=503)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exception: RequestValidationError):
    # Pydantic errors can contain the submitted password as input.
    detail = [{key: error[key] for key in ("loc", "msg", "type")} for error in exception.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


@app.get("/api/saude")
def health():
    with storage.connect() as connection:
        connection.execute("SELECT 1 FROM naap_mvp.query_snapshot LIMIT 1")
    with accounts.connect_api() as connection:
        connection.execute("SELECT 1 FROM naap_auth.session LIMIT 1")
        available = connection.execute(
            "SELECT to_regprocedure('naap_auth.notification_settings(text,jsonb)') IS NOT NULL "
            "AND to_regprocedure('naap_auth.portfolio_note(text,text,text,text,integer)') IS NOT NULL "
            "AND to_regprocedure('naap_auth.team_directory(text)') IS NOT NULL "
            "AND to_regprocedure('naap_auth.ordinary_login_ready(text,text)') IS NOT NULL"
            " AND to_regprocedure('naap_auth.member_notices(text)') IS NOT NULL"
        ).fetchone()[0]
        if not available:
            raise HTTPException(503, "A migração do perfil ainda está pendente.")
    if not auth.PUBLIC_ORIGIN:
        with accounts.connect_general_admin() as connection:
            connection.execute("SELECT 1 FROM naap_auth.general_session LIMIT 1")
    return {"status": "ok"}


@app.get("/api/licitacoes", dependencies=[Bids])
def read_cache(search: Annotated[pncp.Search, Query()]):
    return {"result": storage.load(search)}


@app.get("/api/licitacoes/documentos")
async def list_documents(control: Annotated[str, Query(pattern=pncp.DOCUMENT_CONTROL_PATTERN)],
                         request: Request, session: Annotated[auth.Session, Bids]):
    global last_documents_attempt
    auth.require_browser_session(request, session, required=True)
    if not documents_lock.acquire(blocking=False):
        raise HTTPException(409, "Já existe uma consulta de documentos em andamento.")
    try:
        if monotonic() - last_documents_attempt < 1:
            raise HTTPException(429, "Aguarde um momento antes de consultar os documentos novamente.")
        last_documents_attempt = monotonic()
        return {"documents": await pncp.fetch_documents(control)}
    except pncp.PncpError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    finally:
        documents_lock.release()


@app.post("/api/licitacoes/atualizar", dependencies=[Bids])
async def refresh(search: pncp.Search, request: Request):
    global last_attempt
    auth.require_origin(request, required=True)
    if not fetch_lock.acquire(blocking=False):
        raise HTTPException(409, "Já existe uma consulta ao PNCP em andamento.")
    try:
        if monotonic() - last_attempt < 3:
            raise HTTPException(429, "Aguarde alguns segundos antes de consultar novamente.")
        last_attempt = monotonic()
        try:
            result = await pncp.fetch_page(search)
        except pncp.PncpError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"result": await run_in_threadpool(storage.save, search, result)}
    finally:
        fetch_lock.release()


# Precisa ficar por último: qualquer outra rota tem prioridade.
@app.get("/{page:path}", include_in_schema=False)
def single_page_app(page: str):
    path = "/" + page.rstrip("/")
    if path in SPA_ROUTES or path.startswith(SPA_PREFIXES):
        index = FRONTEND / "index.html"
        if not index.is_file():
            raise HTTPException(503, "Interface não compilada. Rode o build do frontend (dev.ps1 faz isso).")
        return FileResponse(index)
    if path in LEGACY_ROUTES:
        return RedirectResponse(LEGACY_ROUTES[path], status_code=308)
    raise HTTPException(404)
