"""Auditoria de segurança do Monitor NAAP (ataques reais contra uma instância de teste).

Uso (na raiz do repositório):
  local (padrão): bash tests/security/stack.sh && . /tmp/naap-audit/env && /tmp/naap-audit/venv/bin/python -m tests.security.audit
  homologação:   python -m tests.security.audit --base-url http://127.0.0.1:8011 --somente-leitura
                 (credenciais opcionais: NAAP_AUDIT_MEMBER=usuario:senha, NAAP_AUDIT_LEAD=..., NAAP_AUDIT_ADMIN=...)

Só rode contra o próprio Monitor NAAP (contêiner local ou homologação). Os ataques de escrita
(cadastros, avisos, upload de backup) só rodam no modo local, que cria contas e grupos de teste.
Saída: resumo no terminal e relatório JSON em --saida (padrão /tmp/naap-audit/relatorio.json).
"""
import argparse
import gzip
import json
import os
import re
import secrets
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[2]
ZERO = "00000000-0000-0000-0000-000000000000"
SEARCH = {"start": "2026-12-01", "end": "2026-12-01", "modality": 6, "uf": "MA"}
SQLI = ["' OR '1'='1", "1; SELECT pg_sleep(4)--", "'||(SELECT pg_sleep(4))||'", "\" OR 1=1 --",
        "0000001' UNION SELECT username,password_hash FROM naap_auth.credential--", "%27%20OR%201%3D1"]
XSS = '<img src=x onerror=alert(1)><script>alert(document.cookie)</script>'
SEVERITY = {"critica": 4, "alta": 3, "media": 2, "baixa": 1, "info": 0}


@dataclass
class Finding:
    id: str
    category: str
    title: str
    status: str  # ok | falha | alerta | pulado
    severity: str = "info"
    detail: str = ""
    fix: str = ""


@dataclass
class Report:
    target: str
    findings: list = field(default_factory=list)

    def add(self, id, category, title, ok, severity="media", detail="", fix="", warn=False):
        status = "ok" if ok else ("alerta" if warn else "falha")
        self.findings.append(Finding(id, category, title, status, "info" if ok else severity, detail, fix))
        mark = {"ok": "OK  ", "falha": "FALHA", "alerta": "ALERTA"}[status]
        print(f"[{mark}] {id} {title}" + (f" — {detail}" if detail and not ok else ""))

    def skip(self, id, category, title, why):
        self.findings.append(Finding(id, category, title, "pulado", "info", why))
        print(f"[PULO ] {id} {title} — {why}")


class Target:
    def __init__(self, base, host):
        self.base, self.host = base.rstrip("/"), host
        self.origin = f"http://{host}"

    def client(self, host=None):
        return httpx.Client(base_url=self.base, headers={"Host": host or self.host}, timeout=20,
                            follow_redirects=False)


def login(target, credentials, host=None):
    if not credentials:
        return None
    user, password = credentials
    client = target.client(host)
    response = client.post("/api/sessao", json={"username": user, "password": password},
                           headers={"Origin": f"https://{host}" if host else target.origin})
    if response.status_code != 204:
        client.close()
        return None
    client.browser = client.get("/api/sessao").json()["id"]
    client.user = user
    return client


def writes(client, target):
    return {"Origin": target.origin, "X-NAAP-Session": client.browser}


# ---------------------------------------------------------------- rotas (lidas do código)

def routes():
    found = []
    for path in sorted((ROOT / "backend" / "mvp").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        prefix = re.search(r'APIRouter\(prefix="([^"]*)"', text)
        for method, route in re.findall(r'@(?:router|app)\.(get|post|put|delete)\("([^"]*)"', text):
            full = (prefix.group(1) if prefix and "@app." not in route else "") + route
            if full.startswith("/api"):
                found.append((method.upper(), full, path.name))
    return sorted(set(found))


def concrete(route):
    return (route.replace("{backup_id}", ZERO).replace("{notice}", ZERO).replace("{target}", ZERO)
            .replace("{municipality}", "9900001").replace("{tool}", "validador-cnpj").replace("{channel}", "email"))


# ---------------------------------------------------------------- 1. superfície e cabeçalhos

def surface(report, target):
    with target.client() as c:
        page = c.get("/")
        h = {k.lower(): v for k, v in page.headers.items()}
        csp = h.get("content-security-policy", "")
        report.add("A01", "Cabeçalhos", "CSP restritiva (default-src 'self', sem unsafe-inline/eval)",
                   "default-src 'self'" in csp and "unsafe" not in csp, "alta", csp)
        report.add("A02", "Cabeçalhos", "Anti-clickjacking (frame-ancestors 'none')", "frame-ancestors 'none'" in csp, "media")
        report.add("A03", "Cabeçalhos", "X-Content-Type-Options nosniff", h.get("x-content-type-options") == "nosniff", "baixa")
        report.add("A04", "Cabeçalhos", "Referrer-Policy no-referrer", h.get("referrer-policy") == "no-referrer", "baixa")
        api = c.get("/api/sessao")
        report.add("A05", "Cabeçalhos", "API com Cache-Control no-store", "no-store" in api.headers.get("cache-control", ""), "media")
        report.add("A06", "Cabeçalhos", "Servidor não anuncia versão", not re.search(r"\d", api.headers.get("server", "")), "baixa",
                   api.headers.get("server", ""))
        missing = [k for k in ("permissions-policy", "cross-origin-opener-policy") if k not in h]
        report.add("A07", "Cabeçalhos", "Permissions-Policy e COOP presentes", not missing, "baixa",
                   "faltam: " + ", ".join(missing), "Adicionar Permissions-Policy (camera=(), microphone=(), geolocation=()) "
                   "e Cross-Origin-Opener-Policy: same-origin no middleware security_headers (app.py).", warn=True)

        leaks = {}
        for path in ("/docs", "/redoc", "/openapi.json", "/.env", "/.git/config", "/static/index.html",
                     "/static/../backend/mvp/auth.py", "/static/..%2f..%2fbackend%2fmvp%2fauth.py",
                     "/static/assets/..%2f..%2f..%2fbackend%2fmvp%2faccounts.py", "/static/%2e%2e/%2e%2e/etc/passwd",
                     "/api/../.env", "/server-status", "/admin", "/backend/mvp/auth.py", "/infrastructure/secrets/mvp/postgres_password"):
            r = c.get(path)
            if r.status_code == 200 and ('<div id="root">' not in r.text or path.startswith("/static/..")):
                leaks[path] = r.status_code
            if re.search(r"(def |import |root:x:|password_hash|\[core\])", r.text):
                leaks[path] = "conteúdo sensível"
        report.add("B01", "Exposição", "Arquivos internos, docs da API e path traversal bloqueados", not leaks, "critica", str(leaks))

        bad_host = c.get("/api/saude", headers={"Host": "evil.example"})
        report.add("B02", "Exposição", "Host desconhecido recusado (Host header injection)", bad_host.status_code == 400, "media",
                   f"HTTP {bad_host.status_code}")
        for name, body in (("JSON quebrado", b'{"username":'), ("tipo errado", b'[1,2,3]'), ("bytes", b"\xff\xfe\x00")):
            r = c.post("/api/sessao", content=body, headers={"Content-Type": "application/json"})
            report.add("B03", "Exposição", f"Erro sem stack trace ({name})",
                       r.status_code < 500 and "Traceback" not in r.text and "psycopg" not in r.text, "media", f"HTTP {r.status_code}")
        trace = c.request("TRACE", "/")
        report.add("B04", "Exposição", "Método TRACE desabilitado", trace.status_code in (404, 405), "baixa", f"HTTP {trace.status_code}")


# ---------------------------------------------------------------- 2. autenticação e sessão

def unauthenticated(report, target):
    open_routes = {"/api/saude"}
    exposed = []
    with target.client() as c:
        for method, route, source in routes():
            if route in open_routes:
                continue
            r = c.request(method, concrete(route), json={} if method in ("POST", "PUT") else None,
                          headers={"Origin": target.origin})
            if route == "/api/sessao" and method in ("POST", "DELETE"):
                continue
            if r.status_code < 300 or r.status_code >= 500:
                exposed.append(f"{method} {route} ({source}) → {r.status_code}")
    report.add("C01", "Autenticação", f"Todas as {len(routes())} rotas /api exigem sessão", not exposed, "critica", "; ".join(exposed))
    with target.client() as c:
        forged = {"naap_session": "A" * 43, "naap_general_session": "' OR 1=1 --" + "A" * 32}
        bad = [c.get("/api/minhas-carteiras", cookies={k: v}).status_code for k, v in forged.items()]
        report.add("C02", "Sessão", "Cookie forjado ou com SQL não abre sessão", all(s == 401 for s in bad), "critica", str(bad))


TUNNEL = "monitor.audit.invalid"


def from_address(target, address):
    """Cliente que chega pelo túnel com o IP informado pelo Cloudflare (só na cópia local, sem Access)."""
    client = target.client(TUNNEL)
    client.headers.update({"Origin": f"https://{TUNNEL}", "Cf-Connecting-IP": address})
    return client


def brute_force(report, target, real_user, local):
    with target.client() as c:
        user = "audit-nao-existe-" + secrets.token_hex(3)
        codes = [c.post("/api/sessao", json={"username": user, "password": f"x{i}"}).status_code for i in range(7)]
        report.add("D01", "Força bruta", "Bloqueio após 5 senhas erradas no mesmo usuário", codes[5:] == [429, 429], "alta", str(codes))
        if not local:
            # Na homologação o IP de quem entra pelo SSH é o do próprio administrador: o teste o bloquearia por 10 min.
            report.skip("D02", "Força bruta", "Limite por IP contra password spraying", "só na cópia local (bloquearia o IP do SSH)")
            report.skip("D04", "Disponibilidade", "Enxurrada de logins", "só na cópia local (bloquearia o IP do SSH)")
        else:
            with from_address(target, "203.0.113.7") as attacker:
                sprayed = [attacker.post("/api/sessao", json={"username": f"audit-spray-{secrets.token_hex(3)}",
                                                              "password": "Senha@123"}).status_code for _ in range(25)]
            report.add("D02", "Força bruta", "Limite por origem/IP contra password spraying (muitos usuários, 1 senha cada)",
                       429 in sprayed, "media", f"{sprayed.count(401)} de 25 tentativas aceitas antes do bloqueio",
                       "O limite atual é só por usuário (auth.failed_attempts). Somar um limite por IP (Cf-Connecting-IP "
                       "via túnel / IP do cliente) e uma janela global, e registrar falhas no log de atividade.")
        if real_user:
            def timed(username):
                samples = []
                for _ in range(4):
                    started = time.perf_counter()
                    c.post("/api/sessao", json={"username": username, "password": "errada-" + secrets.token_hex(4)})
                    samples.append(time.perf_counter() - started)
                return statistics.median(samples)
            known, unknown = timed(real_user), timed("audit-ghost-" + secrets.token_hex(3))
            report.add("D03", "Força bruta", "Tempo de resposta não revela se o usuário existe",
                       abs(known - unknown) < max(0.08, 0.35 * unknown), "media", f"existente {known:.3f}s, inexistente {unknown:.3f}s")
            if not local:
                return
            from concurrent.futures import ThreadPoolExecutor
            def flood(i):
                with from_address(target, f"198.51.100.{i % 3 + 1}") as attacker:
                    return attacker.post("/api/sessao", json={"username": "audit-flood-" + secrets.token_hex(3), "password": "x"}).status_code
            with ThreadPoolExecutor(12) as pool, from_address(target, "192.0.2.50") as user_client:
                attack = [pool.submit(flood, i) for i in range(24)]
                time.sleep(0.05)
                legit = user_client.post("/api/sessao", json={"username": real_user, "password": "senha-errada-legitima"}).status_code
                codes = [f.result() for f in attack]
            report.add("D04", "Disponibilidade", "Enxurrada de logins não bloqueia o login de quem tem conta",
                       legit != 429, "media", f"usuário legítimo recebeu HTTP {legit}; atacante: {codes.count(429)} de 24 com 429",
                       "auth.login_lock é global e não espera: durante um ataque todo mundo recebe 429. Trocar por uma fila "
                       "curta (Semaphore com timeout de 2-3 s) e combinar com limite por IP.")
            time.sleep(61)  # libera o bloqueio desse usuário antes dos próximos testes


def session_checks(report, target, member):
    if not member:
        return report.skip("E01", "Sessão", "Flags do cookie e revogação", "sem credencial de contador")
    user, password = member
    with target.client() as c:
        c.cookies.set("naap_session", "F" * 43)
        r = c.post("/api/sessao", json={"username": user, "password": password}, headers={"Origin": target.origin})
        cookie = r.headers.get("set-cookie", "").lower()
        report.add("E01", "Sessão", "Cookie HttpOnly + SameSite + validade de 8h",
                   "httponly" in cookie and "samesite=lax" in cookie and "max-age=28800" in cookie, "alta", cookie[:120])
        token = (re.search(r"naap_session=([^;]+)", r.headers.get("set-cookie", "")) or [None, None])[1]
        c.cookies.clear()
        c.cookies.set("naap_session", token or "")
        report.add("E02", "Sessão", "Sem fixação de sessão (token novo a cada login)", token and token != "F" * 43, "alta")
        report.add("E03", "Sessão", "Token com 256 bits de entropia", token and len(token) >= 43, "alta")
        browser = c.get("/api/sessao").json()["id"]
        stale = c.post("/api/alertas/lidos", headers={"Origin": target.origin, "X-NAAP-Session": "x" * 64})
        report.add("E04", "Sessão", "Escrita exige o vínculo X-NAAP-Session da página", stale.status_code == 409, "media",
                   f"HTTP {stale.status_code}")
        c.delete("/api/sessao", headers={"Origin": target.origin, "X-NAAP-Session": browser})
        replay = target.client()
        replay.cookies.set("naap_session", token)
        report.add("E05", "Sessão", "Logout revoga o token no servidor (replay falha)",
                   replay.get("/api/minhas-carteiras").status_code == 401, "alta")
        replay.close()
    with target.client("monitor.audit.invalid") as tunnel:
        r = tunnel.post("/api/sessao", json={"username": user, "password": password},
                        headers={"Origin": "https://monitor.audit.invalid"})
        if r.status_code == 204:
            report.add("E06", "Sessão", "Cookie Secure pelo endereço público (túnel)", "secure" in r.headers.get("set-cookie", "").lower(), "alta")
        else:
            report.skip("E06", "Sessão", "Cookie Secure pelo túnel", f"túnel não configurado nesta instância (HTTP {r.status_code})")


# ---------------------------------------------------------------- 3. CSRF / origem

def csrf(report, target, member):
    if not member:
        return report.skip("F01", "CSRF", "Origem nas escritas", "sem sessão de contador")
    cases = {"sem Origin": {}, "Origin de terceiro": {"Origin": "https://evil.example"}, "Origin null": {"Origin": "null"},
             "Origin http do túnel": {"Origin": "http://monitor.audit.invalid"}}
    bad = []
    for name, headers in cases.items():
        r = member.post("/api/alertas/lidos", headers={**headers, "X-NAAP-Session": member.browser})
        if r.status_code != 403:
            bad.append(f"{name} → {r.status_code}")
    report.add("F01", "CSRF", "Escritas recusam origem ausente, externa ou null", not bad, "alta", "; ".join(bad))
    r = member.post("/api/sessao", json={"username": "x" * 5, "password": "y"}, headers={"Origin": "https://evil.example"})
    report.add("F02", "CSRF", "Login recusa origem externa (login CSRF)", r.status_code == 403, "media", f"HTTP {r.status_code}")
    form = member.post("/api/alertas/lidos", content="a=1", headers={"Content-Type": "application/x-www-form-urlencoded",
                                                                     "Origin": "https://evil.example"})
    report.add("F03", "CSRF", "Formulário HTML de outro site não executa escrita", form.status_code in (403, 409, 422), "alta",
               f"HTTP {form.status_code}")
    pre = member.options("/api/avisos", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    report.add("F04", "CSRF", "Sem CORS liberado para outros sites", "access-control-allow-origin" not in pre.headers, "alta",
               pre.headers.get("access-control-allow-origin", ""))


# ---------------------------------------------------------------- 4. controle de acesso (IDOR / papéis)

def access_control(report, target, member, lead, admin, other):
    if member:
        denied = {"/api/gestao": None, "/api/gestao/mapa": None, "/api/gestao/administradores": None,
                  "/api/gestao/backups": None, "/api/gestao/visao-geral": None, "/api/gestao/atividade": None,
                  "/api/perfil/equipe": None, f"/api/gestao/backups/{ZERO}/arquivo": None}
        leaks = [f"{p} → {s}" for p in denied if (s := member.get(p, headers={"X-NAAP-Session": member.browser}).status_code) < 300]
        report.add("G01", "Controle de acesso", "Contador não lê Gestão, backups nem visão da liderança", not leaks, "critica", "; ".join(leaks))
        h = writes(member, target)
        escalations = {
            "criar administrador": member.post("/api/gestao/administradores", headers=h, json={
                "operation": "create-administrator", "username": "audit.hacker", "name": "x", "password": "Senha@12345"}),
            "virar líder": member.post("/api/gestao", headers=h, json={"operation": "set-role", "group_id": ZERO,
                                                                       "username": member.user, "role": "team-lead"}),
            "ligar ferramenta": member.put("/api/ferramentas/validador-cnpj", headers=h, json={"enabled": False}),
            "restaurar backup": member.post(f"/api/gestao/backups/{ZERO}/restaurar", headers=h, json={"confirm": "RESTAURAR"}),
            "mass assignment": member.post("/api/avisos", headers=h, json={"kind": "geral", "title": "audit", "team_lead": True,
                                                                           "group_id": ZERO, "role": "admin"}),
        }
        bad = [f"{k} → {r.status_code}" for k, r in escalations.items() if r.status_code < 300 or r.status_code >= 500]
        report.add("G02", "Controle de acesso", "Contador não escala privilégio (admin, líder, ferramentas, restore, campos extras)",
                   not bad, "critica", "; ".join(bad))
        stolen = member.get("/api/minhas-carteiras", params={"tenant": ZERO, "account": "admin.demo"})
        report.add("G03", "Controle de acesso", "Parâmetros forjados não trocam o grupo/conta consultados",
                   stolen.status_code == 200 and "Administração" not in stolen.text, "alta")
    else:
        report.skip("G01", "Controle de acesso", "Papéis", "sem sessão de contador")

    if member and other:
        their = other.get("/api/minhas-carteiras").json()
        codes = [m["code"] for m in their.get("municipalities", [])]
        if codes:
            r = member.get(f"/api/perfil/carteiras/{codes[0]}/anotacao", headers={"X-NAAP-Session": member.browser})
            report.add("G04", "IDOR", "Contador não lê anotação de cliente de outro grupo", r.status_code in (403, 404), "critica",
                       f"HTTP {r.status_code}")
            r = member.put(f"/api/perfil/carteiras/{codes[0]}/anotacao", headers=writes(member, target),
                           json={"content": "IDOR", "revision": 0})
            report.add("G05", "IDOR", "Contador não grava anotação de outro grupo", r.status_code in (403, 404, 409), "critica",
                       f"HTTP {r.status_code}")
        # Diretório e solicitações entre grupos são intencionais (colaboração entre contadores):
        # o teste garante que só vão nome/grupo/papel e que ninguém lê pedidos dos outros.
        people = member.get("/api/pessoas").json()
        extra = sorted({k for row in people for k in row} - {"username", "name", "group", "lead", "same_group"})
        report.add("G06", "Exposição", "Diretório de pessoas só expõe nome, grupo e papel", not extra, "alta", str(extra))
        if lead:
            sent = other.post("/api/solicitacoes", headers=writes(other, target),
                              json={"target": lead.user, "subject": "audit privado B->lider", "message": "segredo"})
            listed = member.get("/api/solicitacoes").text
            rid = sent.json().get("id", ZERO) if sent.status_code == 201 else ZERO
            answer = member.post(f"/api/solicitacoes/{rid}/resposta", headers=writes(member, target),
                                 json={"decision": "answered", "reply": "sequestrada"})
            report.add("G07", "IDOR", "Contador não lê nem responde solicitação entre outras pessoas",
                       "audit privado" not in listed and answer.status_code in (403, 404), "critica", f"resposta HTTP {answer.status_code}")
        notice = other.post("/api/avisos", headers=writes(other, target), json={"kind": "geral", "title": "aviso do grupo B"})
        if notice.status_code == 201:
            nid = notice.json().get("id") or ZERO
            r = member.delete(f"/api/avisos/{nid}", headers=writes(member, target))
            report.add("G08", "IDOR", "Contador não arquiva aviso de outro grupo", r.status_code in (403, 404), "alta", f"HTTP {r.status_code}")
            report.add("G09", "IDOR", "Avisos de outro grupo não aparecem", "aviso do grupo B" not in member.get("/api/avisos").text, "alta")
    if lead:
        r = lead.get("/api/gestao/visao-geral")
        report.add("G10", "Controle de acesso", "Líder não acessa Gestão", r.status_code in (403, 404), "critica", f"HTTP {r.status_code}")
        if other:
            report.add("G11", "IDOR", "Relatório do líder não inclui outro grupo", other.user not in lead.get("/api/perfil/equipe/relatorio").text, "alta")
    if admin:
        with target.client("monitor.audit.invalid") as tunnel:
            tunnel.cookies.set("naap_general_session", admin.cookies.get("naap_general_session") or "")
            r = tunnel.get("/api/gestao/backups")
            report.add("G12", "Zero Trust", "Gestão pelo túnel exige Cloudflare Access (cookie roubado não basta)", r.status_code == 404,
                       "critica", f"HTTP {r.status_code}")
            fake = {"none": "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0.eyJlbWFpbCI6ImFkbWluQG5hYXAuY29tLmJyIn0.",
                    "hs256": "eyJhbGciOiJIUzI1NiJ9.eyJlbWFpbCI6ImFkbWluQG5hYXAuY29tLmJyIiwiZXhwIjo5OTk5OTk5OTk5fQ.c2lnbmF0dXJh"}
            bad = [k for k, jwt in fake.items()
                   if tunnel.get("/api/gestao/backups", headers={"Cf-Access-Jwt-Assertion": jwt}).status_code != 404]
            report.add("G13", "Zero Trust", "JWT do Access forjado (alg none / HS256) recusado", not bad, "critica", str(bad))
            login_tunnel = tunnel.post("/api/sessao", json={"username": "admin.demo", "password": "x"},
                                       headers={"Origin": "https://monitor.audit.invalid"})
            report.add("G14", "Zero Trust", "Login de admin pelo túnel não revela se a conta existe",
                       login_tunnel.status_code in (401, 429), "media", f"HTTP {login_tunnel.status_code}")
    else:
        report.skip("G12", "Zero Trust", "Gestão pelo túnel", "sem sessão de administrador")


# ---------------------------------------------------------------- 5. injeção e XSS

def injection(report, target, member, admin, read_only):
    client = member or admin
    if not client:
        return report.skip("H01", "Injeção", "SQL injection", "sem sessão")
    slow, errors = [], []
    probes = []
    for payload in SQLI:
        probes += [("GET", "/api/cnpj", {"params": {"numero": payload}}),
                   ("GET", "/api/licitacoes", {"params": {**SEARCH, "uf": payload}}),
                   ("GET", "/api/licitacoes", {"params": {**SEARCH, "cnpj": payload}}),
                   ("GET", f"/api/perfil/carteiras/{payload}/anotacao", {"headers": {"X-NAAP-Session": client.browser}}),
                   ("GET", "/api/perfil/carteiras/9900001/anotacao", {"params": {"cnpj": payload},
                                                                      "headers": {"X-NAAP-Session": client.browser}}),
                   ("POST", "/api/sessao", {"json": {"username": payload, "password": payload}})]
        if admin:
            probes += [("GET", "/api/gestao", {"params": {"group_id": payload}}),
                       ("GET", "/api/gestao/atividade", {"params": {"antes": payload, "grupo": payload}})]
        if not read_only:
            probes += [("POST", "/api/solicitacoes", {"json": {"target": payload[:64], "subject": "sqli " + payload[:100],
                                                               "message": payload}, "headers": writes(client, target)})]
    for method, path, kwargs in probes:
        use = admin if "/gestao" in path else client
        started = time.perf_counter()
        r = use.request(method, path, **kwargs)
        elapsed = time.perf_counter() - started
        if elapsed > 3.5:
            slow.append(f"{path} {elapsed:.1f}s")
        if r.status_code >= 500 or re.search(r"syntax error|psycopg|password_hash|scrypt-v1", r.text):
            errors.append(f"{method} {path} → {r.status_code}")
    report.add("H01", "Injeção", f"SQL injection em {len(probes)} pontos (erro, vazamento ou atraso)", not slow and not errors,
               "critica", "; ".join(slow + errors))
    traversal = client.get("/api/cnpj", params={"numero": "../../../../etc/passwd"})
    report.add("H02", "Injeção", "SSRF/path traversal na consulta de CNPJ", traversal.status_code == 422, "alta",
               f"HTTP {traversal.status_code}")
    if read_only:
        return report.skip("H03", "XSS", "XSS armazenado", "modo somente leitura")
    h = writes(client, target)
    bad_links = [link for link in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "http://evil.example",
                                   "https://ok.example\" onmouseover=\"alert(1)")
                 if client.post("/api/avisos", headers=h, json={"kind": "geral", "title": "audit link", "link": link}).status_code < 300]
    report.add("H03", "XSS", "Link de aviso só aceita https sem aspas/espaço", not bad_links, "alta", str(bad_links))
    r = client.post("/api/avisos", headers=h, json={"kind": "geral", "title": "audit " + XSS[:120], "body": XSS})
    listed = client.get("/api/avisos")
    report.add("H04", "XSS", "Conteúdo com HTML volta como JSON (React escapa ao exibir)",
               r.status_code == 201 and listed.headers.get("content-type", "").startswith("application/json"), "alta",
               f"HTTP {r.status_code}")
    huge = client.post("/api/sessao", content=b'{"username":"' + b"a" * 8_000_000 + b'","password":"x"}',
                       headers={"Content-Type": "application/json"})
    report.add("H05", "DoS", "Corpo gigante (8 MB) no login é recusado sem travar", huge.status_code == 413, "baixa",
               f"HTTP {huge.status_code}", "Limitar o tamanho do corpo (ex.: 1 MB) num middleware ou no proxy/cloudflared, "
               "deixando só /api/gestao/backups/enviar com limite maior.", warn=huge.status_code == 422)
    def chunks():
        for _ in range(48):
            yield b"a" * 65536
    streamed = client.post("/api/avisos", content=chunks(), headers={**writes(client, target), "Content-Type": "application/json"})
    report.add("H06", "DoS", "Envio em partes (sem Content-Length) de 3 MB numa rota JSON é recusado", streamed.status_code in (400, 413),
               "baixa", f"HTTP {streamed.status_code}")


# ---------------------------------------------------------------- 6. backup malicioso

def backup_attacks(report, target, admin, read_only):
    if not admin or read_only:
        return report.skip("I01", "Backup", "Upload de backup malicioso", "exige admin e modo local")
    h = writes(admin, target)
    bomb = gzip.compress(b"{" + b" " * (450 * 1024 * 1024) + b"}", compresslevel=9)
    r = admin.post("/api/gestao/backups/enviar", headers={**h, "Content-Type": "application/gzip"}, content=bomb)
    report.add("I01", "Backup", "Zip bomb (450 MB descompactado) recusada", r.status_code == 413, "alta", f"HTTP {r.status_code}")
    evil_tables = {"format": "naap-monitor-backup", "schema_version": 999, "tables": {
        "pg_catalog.pg_authid": [{"rolname": "hacker", "rolsuper": True}],
        "naap_auth.credential; DROP TABLE naap_auth.session; --": [], "naap_auth.general_admin": [{"username": "hacker"}]}}
    r = admin.post("/api/gestao/backups/enviar", headers={**h, "Content-Type": "application/json"}, content=json.dumps(evil_tables))
    report.add("I02", "Backup", "Backup forjado (tabela do sistema, nome com SQL) recusado no envio", r.status_code in (409, 422), "critica",
               f"HTTP {r.status_code}")
    created = admin.post("/api/gestao/backups/enviar", headers={**h, "Content-Type": "application/json"},
                         content=json.dumps({"tables": "x"}))
    report.add("I03", "Backup", "Estrutura inválida recusada", created.status_code == 422, "alta", f"HTTP {created.status_code}")
    listed = admin.get("/api/gestao/backups").text
    report.add("I04", "Backup", "Listagem de backups não expõe hashes de senha", "scrypt-v1" not in listed, "alta")


def provisional_password(report, target, other, read_only):
    """Senha provisória (dada pela Gestão) precisa ser trocada antes de usar a API."""
    if read_only or not other or "NAAP_DB_ADMIN_PASSWORD_FILE" not in os.environ:
        return report.skip("G15", "Autenticação", "Senha provisória", "exige modo local")
    from backend.mvp.accounts import connection
    with connection(os.environ["NAAP_DB_ADMIN_USER"], "NAAP_DB_ADMIN_PASSWORD_FILE") as db:
        db.execute("UPDATE naap_auth.credential SET must_change_password = true WHERE username = %s", (other.user,))
    try:
        r = other.get("/api/solicitacoes")
        report.add("G15", "Autenticação", "API barra conta com senha provisória até a troca", r.status_code in (401, 403), "media",
                   f"HTTP {r.status_code} com must_change_password ativo",
                   "Hoje só a interface (FirstAccess.jsx) obriga a troca. Quem recebeu a senha (ou a interceptou) usa a API "
                   "normalmente. Em auth.require_session, recusar (403) qualquer rota fora de /api/sessao, /api/minhas-carteiras "
                   "e /api/perfil/senha enquanto must_change_password = true.", warn=True)
    finally:
        with connection(os.environ["NAAP_DB_ADMIN_USER"], "NAAP_DB_ADMIN_PASSWORD_FILE") as db:
            db.execute("UPDATE naap_auth.credential SET must_change_password = false WHERE username = %s", (other.user,))


# ---------------------------------------------------------------- 7. análise estática

def static(report):
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split() or \
        [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts and "node_modules" not in p.parts]
    secret_re = re.compile(r"(?i)(-----BEGIN [A-Z ]*PRIVATE KEY|AKIA[0-9A-Z]{16}|xox[bap]-[0-9A-Za-z-]{10,}|ghp_[0-9A-Za-z]{30,}|"
                           r"sk-[A-Za-z0-9_-]{20,}|xkeysib-[0-9a-f]{20,}|\b\d{8,10}:[A-Za-z0-9_-]{35}\b|"
                           r"(password|senha|secret|token|api_key)\s*[=:]\s*['\"][^'\"\s{}$<:]{8,}['\"])")
    hits, tracked_secrets = [], []
    for name in files:
        path = ROOT / name
        if name.startswith(("infrastructure/secrets", ".env")) and name != ".env.example":
            tracked_secrets.append(name)
        if path.suffix in {".png", ".ico", ".lock"} or not path.is_file() or path.stat().st_size > 2_000_000 or "tests/security" in name:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if secret_re.search(line) and not re.search(r"example|exemplo|fixture|incorreta|placeholder|<|\$\{|PASSWORD :'\w+'", line, re.I):
                hits.append(f"{name}:{number}")
    report.add("J01", "Segredos", "Nenhuma chave/senha real no código ou na documentação", not hits, "critica", ", ".join(hits[:15]),
               "Mover o valor para NAAP_SECRET_DIR e trocar a credencial exposta.")
    report.add("J02", "Segredos", "Pastas de segredos fora do Git", not tracked_secrets, "critica", ", ".join(tracked_secrets))
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8") if (ROOT / ".gitignore").is_file() else ""
    report.add("J03", "Segredos", ".gitignore cobre segredos e .env", "secrets" in ignore and ".env" in ignore, "alta")

    python = [p for p in (ROOT / "backend").rglob("*.py")]
    risky = []
    for path in python:
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(r"execute\(\s*f[\"']", line) and not re.search(r"\{(table|function)\}", line):
                risky.append(f"{path.name}:{number} SQL com f-string")
            if re.search(r"shell=True|os\.system\(|pickle\.loads|yaml\.load\(|verify=False|eval\(|exec\(", line):
                risky.append(f"{path.name}:{number} {line.strip()[:60]}")
    report.add("J04", "Código", "Sem SQL montado com dados do usuário, eval, shell ou TLS desligado", not risky, "alta", "; ".join(risky))
    definer = []
    for path in sorted((ROOT / "infrastructure").rglob("*.sql")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"CREATE (?:OR REPLACE )?FUNCTION\s+([\w.]+).*?\$function\$", text, re.S | re.I):
            header = match.group(0).upper()
            if "SECURITY DEFINER" in header and "SEARCH_PATH" not in header:
                definer.append(f"{path.name}:{match.group(1)}")
    report.add("J05", "Banco", "Funções SECURITY DEFINER fixam search_path", not definer, "alta", ", ".join(definer))
    jsx = [p for p in (ROOT / "frontend" / "src").rglob("*.js*")]
    sinks = [f"{p.name}:{n}" for p in jsx for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
             if re.search(r"dangerouslySetInnerHTML|\.innerHTML\s*=|eval\(|new Function\(|document\.write|localStorage\.setItem\([^)]*(token|senha|password)", line, re.I)]
    report.add("J06", "Front-end", "Sem sinks de XSS nem token em localStorage", not sinks, "alta", ", ".join(sinks))
    blank = [f"{p.name}:{n}" for p in jsx for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
             if 'target="_blank"' in line and "noopener" not in line]
    report.add("J07", "Front-end", "Links externos com rel=noopener (tabnabbing)", not blank, "baixa", ", ".join(blank))


def dependencies(report):
    venv = Path(sys.executable).parent
    audit = venv / "pip-audit"
    if audit.exists():
        r = subprocess.run([str(audit), "-r", str(ROOT / "backend/mvp/requirements.txt"), "-f", "json", "--progress-spinner", "off"],
                           capture_output=True, text=True, timeout=300)
        try:
            vulns = [f"{d['name']} {d['version']}: {', '.join(v['id'] for v in d['vulns'])}"
                     for d in json.loads(r.stdout)["dependencies"] if d.get("vulns")]
            report.add("K01", "Dependências", "Pacotes Python sem CVE conhecida (pip-audit)", not vulns, "alta", "; ".join(vulns),
                       "Atualizar a versão fixada em backend/mvp/requirements.txt.")
        except (json.JSONDecodeError, KeyError):
            report.skip("K01", "Dependências", "pip-audit", (r.stderr or r.stdout)[-200:])
    else:
        report.skip("K01", "Dependências", "pip-audit", "pip-audit não instalado (stack.sh instala)")
    web = Path(os.environ.get("NAAP_AUDIT_WORK", "/tmp/naap-audit")) / "web"
    if (web / "node_modules").is_dir():
        r = subprocess.run(["npm", "audit", "--json", "--omit=dev"], cwd=web, capture_output=True, text=True, timeout=300)
        try:
            data = json.loads(r.stdout).get("vulnerabilities", {})
            vulns = [f"{k} ({v['severity']})" for k, v in data.items()]
            report.add("K02", "Dependências", "Pacotes do front-end sem CVE conhecida (npm audit, produção)", not vulns, "media", ", ".join(vulns))
            r = subprocess.run(["npm", "audit", "--json"], cwd=web, capture_output=True, text=True, timeout=300)
            dev = [f"{k} ({v['severity']})" for k, v in json.loads(r.stdout).get("vulnerabilities", {}).items()]
            report.add("K03", "Dependências", "Ferramentas de build sem CVE conhecida (npm audit, dev)", not dev, "baixa", ", ".join(dev),
                       "Só afeta a máquina de build (Vite dev server); atualizar no próximo ciclo.", warn=True)
        except json.JSONDecodeError:
            report.skip("K02", "Dependências", "npm audit", r.stderr[-200:])
    else:
        report.skip("K02", "Dependências", "npm audit", "front-end não instalado em " + str(web))


def ai_risks(report):
    """Riscos de IA: agentes (Claude Code etc.) lendo o repositório ou dados da aplicação."""
    claude = ROOT / ".claude"
    settings = claude / "settings.json"
    permissive = []
    if settings.is_file():
        text = settings.read_text(encoding="utf-8")
        if re.search(r'"(Bash|Bash\(\*\)|\*)"', text) or "bypassPermissions" in text:
            permissive.append("settings.json libera Bash/tudo sem confirmação")
    report.add("L01", "IA", "Configuração de agentes no repo não libera comandos sem confirmação", not permissive, "alta", "; ".join(permissive))
    injected = []
    marker = re.compile(r"(?i)(ignore (all|previous) instructions|ignore as instruções|you are now|system prompt|<\s*/?system\s*>)")
    for path in list((ROOT / "docs").glob("*.md")) + [ROOT / "README.md"] + list((ROOT / "frontend" / "src").rglob("*.jsx")):
        if path.is_file() and marker.search(path.read_text(encoding="utf-8", errors="ignore")):
            injected.append(path.name)
    report.add("L02", "IA", "Sem instruções escondidas para IA (prompt injection) em docs e código", not injected, "media", ", ".join(injected))
    keys = [p.name for p in (ROOT / "backend").rglob("*.py") if re.search(r"(?i)openai|anthropic|api\.anthropic|gpt-", p.read_text(encoding="utf-8"))]
    report.add("L03", "IA", "Nenhuma chamada de LLM a partir da API (dados não saem para IA)", not keys, "media", ", ".join(keys), warn=True)


# ---------------------------------------------------------------- fixtures do modo local

def local_fixtures():
    """Cria (uma vez) o grupo 'Auditoria B' com a conta audit.b, para os testes de isolamento."""
    from argparse import Namespace

    from backend.mvp.accounts import connection, hash_password
    from backend.mvp.provision import manage
    password_file = Path(os.environ["NAAP_DB_ADMIN_PASSWORD_FILE"]).with_name("audit_password")
    if not password_file.exists():
        password_file.write_text(secrets.token_urlsafe(18))
        password_file.chmod(0o600)
    password = password_file.read_text().strip()
    with connection(os.environ["NAAP_DB_ADMIN_USER"], "NAAP_DB_ADMIN_PASSWORD_FILE") as db:
        if not db.execute("SELECT 1 FROM naap_auth.credential WHERE username = 'audit.b'").fetchone():
            run = lambda command, **kw: manage(db, Namespace(command=command, **kw), hash_password(password))
            group = run("group", name="Auditoria B (teste de segurança)")
            run("municipality", tenant=group, ibge="9900003", name="Município B (auditoria)")
            run("account", tenant=group, username="audit.b", name="Conta B da auditoria")
            run("assign", username="audit.b", ibge="9900003", cnpj=None)
    demo = Path(os.environ["NAAP_DB_ADMIN_PASSWORD_FILE"]).with_name("demo_password").read_text().strip()
    return {"admin": ("admin.demo", demo), "lead": ("lider.demo", demo), "member": ("contador.demo", demo),
            "other": ("audit.b", password)}


def credentials_from_env():
    found = {}
    for role in ("admin", "lead", "member", "other"):
        value = os.environ.get(f"NAAP_AUDIT_{role.upper()}", "")
        if ":" in value:
            found[role] = tuple(value.split(":", 1))
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--somente-leitura", action="store_true", help="não cria dados (homologação)")
    parser.add_argument("--rapido", action="store_true", help="pula dependências e o teste de tempo do login")
    parser.add_argument("--saida", default=os.environ.get("NAAP_AUDIT_WORK", "/tmp/naap-audit") + "/relatorio.json")
    args = parser.parse_args()
    host = urlsplit(args.base_url).netloc
    if urlsplit(args.base_url).hostname not in ("127.0.0.1", "localhost"):
        raise SystemExit("Por segurança, a auditoria só roda contra 127.0.0.1/localhost (stack local ou túnel SSH da homologação).")
    local = not args.somente_leitura and "NAAP_DB_ADMIN_PASSWORD_FILE" in os.environ
    creds = local_fixtures() if local else credentials_from_env()
    target = Target(args.base_url, host)
    report = Report(args.base_url)
    print(f"Auditoria de segurança · {args.base_url} · modo {'local (com escrita)' if local else 'somente leitura'}\n")

    surface(report, target)
    unauthenticated(report, target)
    static(report)
    ai_risks(report)
    if not args.rapido:
        dependencies(report)
        brute_force(report, target, (creds.get("member") or (None,))[0], local)
    session_checks(report, target, creds.get("member"))
    sessions = {role: login(target, creds.get(role)) for role in ("member", "lead", "admin", "other")}
    csrf(report, target, sessions["member"])
    access_control(report, target, sessions["member"], sessions["lead"], sessions["admin"], sessions["other"])
    injection(report, target, sessions["member"], sessions["admin"], not local)
    backup_attacks(report, target, sessions["admin"], not local)
    provisional_password(report, target, sessions["other"], not local)

    failures = [f for f in report.findings if f.status in ("falha", "alerta")]
    failures.sort(key=lambda f: -SEVERITY[f.severity])
    Path(args.saida).parent.mkdir(parents=True, exist_ok=True)
    Path(args.saida).write_text(json.dumps({"target": report.target, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                            "findings": [asdict(f) for f in report.findings]}, ensure_ascii=False, indent=2))
    counts = {s: sum(f.status == s for f in report.findings) for s in ("ok", "falha", "alerta", "pulado")}
    print(f"\nResumo: {counts['ok']} ok · {counts['falha']} falhas · {counts['alerta']} alertas · {counts['pulado']} pulados")
    for f in failures:
        print(f"  [{f.severity.upper()}] {f.id} {f.title}: {f.detail}" + (f"\n      correção: {f.fix}" if f.fix else ""))
    print(f"Relatório: {args.saida}")
    sys.exit(1 if any(f.status == "falha" and SEVERITY[f.severity] >= 3 for f in report.findings) else 0)


if __name__ == "__main__":
    main()
