import io
import os
import secrets
import zipfile
import subprocess
import sys
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
from psycopg.types.json import Jsonb

from backend.mvp.accounts import connect_api, connection, hash_password, session_digest
from backend.mvp.auth import GENERAL_COOKIE, normalize_origin
from backend.mvp.fiscal import compact_deliveries, parse_cauc
from backend.mvp.permissions import FEATURES
from backend.mvp.provision import manage


def operator():
    return connection(os.environ["NAAP_DB_ADMIN_USER"], "NAAP_DB_ADMIN_PASSWORD_FILE")


def as_operator(db, command, password=None, **arguments):
    return manage(db, Namespace(command=command, **arguments), password)


BID_NOTIFICATIONS = ("notif-licitacao-nova", "notif-licitacao-alteracao", "notif-licitacao-prazo", "notif-contrato")


def grant_bids(db, *usernames):
    db.cursor().executemany("INSERT INTO naap_auth.account_feature (username, feature_key, enabled) VALUES (%s, %s, true)",
                   [(name, feature) for name in usernames for feature in ("consulta-pncp", *BID_NOTIFICATIONS)])


def spa(client, path):
    page = expect(client.get(path), 200)
    assert '<div id="root">' in page.text and "text/html" in page.headers["content-type"]
    return page


def expect(response, status):
    if response.status_code != status:
        raise AssertionError(f"{response.request.method} {response.request.url.path}: "
                             f"expected HTTP {status}, got {response.status_code}")
    return response


def verify_password_reset(settings, tenant, old_hash, old_password):
    username = "fixture-password-reset"
    new_password = secrets.token_urlsafe(27)
    with operator() as db:
        as_operator(db, "account", old_hash, tenant=tenant, username=username, name="Teste de senha")
    with httpx.Client(**settings) as client:
        expect(client.post("/api/sessao", json={"username": username, "password": old_password}), 204)
        expect(client.get("/api/sessao"), 200)
        with operator() as db:
            as_operator(db, "reset-password", hash_password(new_password), username=username)
            assert db.execute(
                "SELECT count(*) FROM naap_portfolio.audit_event "
                "WHERE tenant_id = %s AND action = 'account.password_reset'", (tenant,),
            ).fetchone()[0] == 1
        with connect_api() as db:
            assert not db.execute("SELECT naap_auth.ordinary_login_ready(%s, %s)",
                                  (username, old_hash)).fetchone()[0]
        expect(client.get("/api/sessao"), 401)
        expect(client.post("/api/sessao", json={"username": username, "password": old_password}), 401)
        expect(client.post("/api/sessao", json={"username": username, "password": new_password}), 204)
        expect(client.delete("/api/sessao"), 204)
    print("PASS: redefinição de senha, revogação de sessão e auditoria.")


def verify_demo_admin(settings, foreign_group, stored, password):
    usernames = ("fixture-admin", "fixture-admin-other")
    with operator() as db:
        for username in usernames:
            as_operator(db, "temporary-admin", stored, username=username)

    origin = {"Origin": "http://127.0.0.1:8010"}
    path = "/api/administracao"
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as other, httpx.Client(**settings) as member:
        expect(admin.get(path), 401)
        expect(admin.post("/api/sessao", json={"username": usernames[0], "password": password}), 204)
        expect(admin.get(path, headers={"X-NAAP-Session": "stale-browser-session"}), 409)
        assert expect(admin.get("/api/minhas-carteiras"), 200).json()["temporary_admin"] is True
        assert expect(admin.get(path), 200).json()["groups"] == []
        expect(admin.post(path + "/grupos", json={"name": "Grupo Novo"}), 403)
        expect(admin.post(path + "/grupos", headers=origin, json={"name": "  "}), 422)
        group = expect(admin.post(path + "/grupos", headers=origin, json={"name": "Grupo Novo"}), 201).json()["id"]
        expect(admin.post(path + "/grupos", headers=origin, json={"name": " grupo novo "}), 409)

        payload = {"group_id": foreign_group, "name": "Contador", "username": "fixture-new", "password": password}
        expect(admin.post(path + "/usuarios", headers=origin, json=payload), 403)
        payload["group_id"] = group
        expect(other.post("/api/sessao", json={"username": usernames[1], "password": password}), 204)
        assert expect(other.get(path), 200).json()["groups"] == []
        expect(other.post(path + "/usuarios", headers=origin, json=payload), 403)
        expect(admin.post(path + "/usuarios", headers=origin, json={**payload, "role": "admin"}), 422)
        expect(admin.post(path + "/usuarios", headers=origin, json=payload), 201)
        expect(admin.post(path + "/usuarios", headers=origin, json=payload), 409)
        assert expect(admin.get(path), 200).json()["groups"] == [{"id": group, "name": "Grupo Novo", "members": 1}]

        expect(member.post("/api/sessao", json={"username": payload["username"], "password": password}), 204)
        assert expect(member.get("/api/minhas-carteiras"), 200).json() == {
            "account": "Contador", "group": "Grupo Novo", "municipalities": [], "profile": "contador",
            "features": [feature for feature in FEATURES if feature not in ("consulta-pncp", "organograma", *BID_NOTIFICATIONS)],
        }
        expect(member.get(path), 403)
        expect(member.post(path + "/grupos", headers=origin, json={"name": "Grupo indevido"}), 403)
        with operator() as db:
            actions = db.execute(
                "SELECT action FROM naap_portfolio.audit_event WHERE actor_account_id = "
                "(SELECT account_id FROM naap_auth.credential WHERE username = %s) ORDER BY action",
                (usernames[0],),
            ).fetchall()
            assert actions == [("account.created",), ("group.created",)]
            db.execute("UPDATE naap_auth.credential SET temporary_admin_until = now() WHERE username = %s",
                       (usernames[0],))
        expect(admin.get(path), 403)
        expect(admin.get("/api/minhas-carteiras"), 401)
        expect(admin.post("/api/sessao", json={"username": usernames[0], "password": password}), 401)
    print("PASS: administração temporária, auditoria, expiração, validação e isolamento entre administradores.")


def verify_general_admin(settings, foreign_group, stored, password):
    username = "fixture-general"
    bootstrap = subprocess.run([sys.executable, "-m", "backend.mvp.provision", "bootstrap-admin",
                               username, "Administração nominal", "--password-stdin"],
                               input=password + "\n", text=True, capture_output=True, check=True)
    assert bootstrap.stdout.strip() == username and not bootstrap.stderr
    with operator() as db:
        stored_hash = db.execute("SELECT password_hash FROM naap_auth.credential WHERE username = %s", (username,)).fetchone()[0]
        assert stored_hash.startswith("scrypt-v1:") and stored_hash != password
        assert db.execute("SELECT count(*), bool_and(rolpassword LIKE 'SCRAM-SHA-256$%') FROM pg_authid "
                          "WHERE rolname IN (current_user, 'naap_mvp_reader', 'naap_portfolio_api', 'naap_general_admin_api')"
                          ).fetchone() == (4, True)
    try:
        with operator() as db:
            as_operator(db, "bootstrap-admin", stored, username="fixture-second", name="Segundo admin")
    except ValueError:
        pass
    else:
        raise AssertionError("Um segundo bootstrap foi aceito")

    path = "/api/gestao"
    origin = {"Origin": "http://127.0.0.1:8010"}
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as member, httpx.Client(**settings) as temporary:
        def change(operation, status=204, **fields):
            return expect(admin.post(path, headers=origin, json={"operation": operation, **fields}), status)

        expect(admin.get(path), 401)
        expect(admin.post("/api/sessao", json={"username": username, "password": password}), 204)
        expect(admin.get(path, headers={"X-NAAP-Session": "stale-browser-session"}), 409)
        profile = expect(admin.get("/api/minhas-carteiras"), 200).json()
        assert profile["general_admin"] and profile["municipalities"] == []
        expect(admin.get(PREFERENCES), 403)
        assert expect(admin.get("/api/alertas"), 200).json() == {"unread": 0, "items": []}
        assert admin.cookies.get(GENERAL_COOKIE) and not admin.cookies.get("naap_session")
        with connect_api() as db:
            assert not db.execute("SELECT 1 FROM naap_auth.credential WHERE username = %s", (username,)).fetchone()
            forged = secrets.token_urlsafe(32)
            db.execute("INSERT INTO naap_auth.session VALUES (%s, %s, now() + interval '1 hour')",
                       (session_digest(forged), username))
        forged_cookie = {"Cookie": f"{GENERAL_COOKIE}={forged}; naap_session={forged}"}
        expect(member.get(path, headers=forged_cookie), 403)
        expect(member.get("/api/minhas-carteiras", headers=forged_cookie), 401)
        for sql in ("SELECT 1 FROM naap_auth.general_session LIMIT 1",
                    "SELECT naap_auth.general_admin_directory(NULL, NULL)",
                    "SELECT naap_auth.general_admin_group_map(NULL)"):
            try:
                with connect_api() as db:
                    db.execute(sql)
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("O papel comum acessou uma operação da Gestão")
        spa(admin, "/gestao/pessoas")
        spa(admin, "/gestao/mapa")
        expect(admin.get("/api/gestao/visao-geral", headers=browser_headers(admin)), 200)
        expect(admin.get(NOTE_A, headers=browser_headers(admin)), 403)
        assert {group["name"] for group in expect(admin.get(path), 200).json()} == {
            "Diretoria", "Grupo A de teste", "Grupo B de teste"
        }
        expect(admin.post(path, json={"operation": "create-group", "name": "Origem ausente"}), 403)
        expect(admin.post(path, headers={"Origin": "https://example.invalid"},
                          json={"operation": "create-group", "name": "Origem externa"}), 403)
        change("create-group", name="Grupo da gestão")
        groups = expect(admin.get(path), 200).json()
        group = next(item["id"] for item in groups if item["name"] == "Grupo da gestão")
        user = {"group_id": group, "username": "fixture-managed"}
        change("create-account", 422, **user, name="Conta", password=password, general_admin=True)
        change("create-account", **user, name="Conta", password=password)
        change("create-account", 409, **user, name="Duplicada", password=password)
        # Validação de clientes: IBGE oficial, dígitos do CNPJ e sede do CNPJ (cache semeado, sem rede).
        with operator() as db:
            db.execute("INSERT INTO naap_auth.cnpj_directory (cnpj, name, ibge_codes, source) VALUES "
                       "(%s, 'Prefeitura de Gravatá', ARRAY['2606408'], 'teste'), "
                       "(%s, 'Câmara de Gravatá', ARRAY['2606408'], 'teste')", (GRAVATA, GRAVATA_RESERVED))
        change("create-municipality", 422, group_id=group, ibge="0000001", name="Município inexistente")
        change("create-municipality", group_id=group, ibge="2606408", name="Nome trocado")
        change("create-municipality", group_id=group, ibge="2600302", name="Agrestina")
        change("create-entity", 422, group_id=group, ibge="2606408", cnpj="00000000000101", name="Dígito errado")
        change("create-entity", 409, group_id=group, ibge="2600302", cnpj=GRAVATA, name="CNPJ de Gravatá em Agrestina")
        change("create-entity", group_id=group, ibge="2606408", cnpj=GRAVATA, name="Entidade da gestão")
        change("create-entity", group_id=group, ibge="2606408", cnpj=GRAVATA_RESERVED, name="Entidade reservada")
        cities = expect(admin.get(path, params={"group_id": group}), 200).json()["municipalities"]
        assert {row["ibge"]: row["name"] for row in cities} == {"2606408": "Gravatá", "2600302": "Agrestina"}
        assert len(expect(admin.get("/api/municipios"), 200).json()) == 5571
        found = expect(admin.get("/api/cnpj", params={"numero": f"{GRAVATA[:2]}.{GRAVATA[2:5]}.{GRAVATA[5:8]}/{GRAVATA[8:12]}-{GRAVATA[12:]}"}), 200)
        assert found.json()["municipalities"] == [{"ibge": "2606408", "name": "Gravatá", "uf": "PE"}]
        expect(admin.get("/api/cnpj", params={"numero": "00000000000101"}), 422)
        access = {**user, "ibge": "2606408", "cnpj": GRAVATA}
        change("assign", 422, **user, ibge=access["ibge"])
        change("assign", 409, **{**access, "group_id": str(foreign_group)})
        change("assign", **access)
        assigned = expect(admin.get(path, params={"group_id": group}), 200).json()
        assignment = assigned["assignments"][0]["id"]
        assert assigned["users"] == [{"username": user["username"], "name": "Conta", "enabled": True,
                                     "change_on_login": True, "exceptions": 0, "job_title": None}]
        assert len(assigned["entities"]) == 2
        expect(member.post("/api/sessao", json={"username": user["username"], "password": password}), 204)
        # Conta criada com senha provisória: nada funciona até a troca (regra no servidor). A administração
        # tira a exigência sem trocar a senha para o resto do roteiro.
        expect(member.post("/api/minhas-carteiras/clientes", headers=browser_headers(member), json={"ibge": "9999999", "city": "X"}), 403)
        expect(admin.post(path, headers=browser_headers(admin),
                          json={"operation": "set-password", **user, "change_on_login": False}), 204)
        expect(member.get("/api/gestao/visao-geral"), 403)
        expect(member.get(path), 403)
        expect(member.post(path, headers=origin, json={"operation": "create-group", "name": "Indevido"}), 403)
        clients = "/api/minhas-carteiras/clientes"
        expect(member.post(clients, headers=browser_headers(member), json={"ibge": "9999999", "city": "X"}), 422)
        expect(member.post(clients, headers=browser_headers(member),
                           json={"ibge": "2600302", "cnpj": GRAVATA, "entity": "Trocado"}), 409)
        expect(member.post(clients, headers=browser_headers(member),
                           json={"ibge": "2606408", "cnpj": "00000000000101", "entity": "Dígito"}), 422)
        # Avisos do sistema: só a Gestão publica, sempre para todos, e chegam ao sino mesmo com o tópico desligado.
        notice = {"severity": "info", "title": "Aviso da conta", "body": "", "client": "", "link": "", "due_on": None}
        expect(member.post("/api/avisos", headers=browser_headers(member), json={**notice, "kind": "manutencao"}), 403)
        expect(member.post("/api/avisos", headers=browser_headers(member), json={**notice, "kind": "geral"}), 201)
        with operator() as db:
            db.execute("INSERT INTO naap_auth.notification_preference (username, publications, changes, deadlines, notices) "
                       "VALUES (%s, true, true, true, false) "
                       "ON CONFLICT (username) DO UPDATE SET notices = false", (user["username"],))
        system = expect(admin.post("/api/avisos", headers=browser_headers(admin), json={
            **notice, "kind": "manutencao", "title": "Sistema fora do ar sábado", "group_id": group}), 201).json()
        assert system["scope"] == "Todos os grupos"
        # A administração publica só comunicados do sistema (migração 0038): aviso de trabalho é recusado.
        for kind in ("geral", "licitacao", "prazo", "servico"):
            expect(admin.post("/api/avisos", headers=browser_headers(admin),
                              json={**notice, "kind": kind, "title": "Aviso comum da gestão", "group_id": group}), 422)
        outage = expect(admin.post("/api/avisos", headers=browser_headers(admin), json={
            **notice, "kind": "indisponibilidade", "severity": "critico", "title": "E-mail fora do ar"}), 201).json()
        assert outage["scope"] == "Todos os grupos"
        assert "Indisponibilidade · E-mail fora do ar" in [item["title"] for item in expect(member.get("/api/alertas"), 200).json()["items"]]
        expect(member.post("/api/avisos", headers=browser_headers(member), json={**notice, "kind": "ferramenta"}), 403)
        titles = [item["title"] for item in expect(member.get("/api/alertas"), 200).json()["items"]]
        assert "Manutenção programada · Sistema fora do ar sábado" in titles and not any("Aviso comum" in t for t in titles)
        # Log de atividade: só contadores e líderes, com o alvo descrito e paginação.
        log = expect(admin.get("/api/gestao/atividade", params={"grupo": group}), 200).json()
        assert [(item["action"], item["target"], item["role"]) for item in log["items"]] == [
            ("notice.created", "Aviso da conta", "contador")], log
        assert log["more"] is False
        # Filtros e separação por pessoa (migração 0045): resumo com pessoas e assuntos, busca literal e assunto.
        summary = log["summary"]
        assert summary["total"] == 1 and summary["areas"] == {"avisos": 1}
        assert [(p["username"], p["count"], p["role"]) for p in summary["people"]] == [(user["username"], 1, "contador")]
        by_person = expect(admin.get("/api/gestao/atividade", params={"pessoa": user["username"], "assunto": "avisos",
                                                                      "periodo": "24h", "busca": "AVISO DA"}), 200).json()
        assert [item["area"] for item in by_person["items"]] == ["avisos"]
        assert expect(admin.get("/api/gestao/atividade", params={"grupo": group, "assunto": "carteira"}), 200).json()["items"] == []
        assert expect(admin.get("/api/gestao/atividade", params={"grupo": group, "busca": "%"}), 200).json()["items"] == []
        expect(admin.get("/api/gestao/atividade", params={"assunto": "licitacoes"}), 422)
        expect(admin.get("/api/gestao/atividade", params={"pessoa": "Fulano Maiúsculo"}), 422)
        recent = expect(admin.get("/api/gestao/visao-geral"), 200).json()["recent_activity"]
        assert all(item["role"] in ("lider", "contador", "diretor") for item in recent) and recent
        # Avisos arquivados: só a Gestão consulta, restaura e exclui de vez (junto com os alertas do sino).
        archived = "/api/gestao/avisos-arquivados"
        expect(member.get(archived), 403)
        expect(admin.delete(f"/api/avisos/{system['id']}", headers=browser_headers(admin)), 204)
        listed = expect(admin.get(archived, headers=browser_headers(admin)), 200).json()
        assert [item["id"] for item in listed] == [system["id"]] and listed[0]["archived_at"], listed
        assert system["id"] not in [item["id"] for item in expect(admin.get("/api/avisos"), 200).json()]
        restore = {"operation": "restore", "notice_id": system["id"]}
        expect(admin.post(archived, headers={"X-NAAP-Session": browser_headers(admin)["X-NAAP-Session"]}, json=restore), 403)
        expect(admin.post(archived, headers=browser_headers(admin), json={"operation": "restore"}), 422)
        assert expect(admin.post(archived, headers=browser_headers(admin), json=restore), 200).json() == {"count": 1}
        assert system["id"] in [item["id"] for item in expect(admin.get("/api/avisos"), 200).json()]
        expect(admin.post(archived, headers=browser_headers(admin), json=restore), 404)
        expect(admin.post(archived, headers=browser_headers(admin), json={"operation": "delete", "notice_id": system["id"]}), 404)
        expect(admin.delete(f"/api/avisos/{system['id']}", headers=browser_headers(admin)), 204)
        assert expect(admin.post(archived, headers=browser_headers(admin),
                                 json={"operation": "delete", "notice_id": system["id"]}), 200).json() == {"count": 1}
        assert expect(admin.get(archived, headers=browser_headers(admin)), 200).json() == []
        titles = [item["title"] for item in expect(member.get("/api/alertas"), 200).json()["items"]]
        assert not any("Sistema fora do ar" in title for title in titles), titles
        with operator() as db:
            assert db.execute("SELECT count(*) FROM naap_auth.notice WHERE notice_id = %s", (system["id"],)).fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM naap_portfolio.audit_event WHERE resource_key = %s "
                              "AND action IN ('notice.restored', 'notice.deleted')", (system["id"],)).fetchone() == (2,)
        assert expect(admin.post(archived, headers=browser_headers(admin), json={"operation": "delete-all"}), 200).json() == {"count": 0}
        with operator() as db:
            own = db.execute("SELECT tenant_id FROM naap_auth.credential WHERE username = %s", (username,)).fetchone()[0]
        expect(admin.get("/api/gestao/atividade", params={"grupo": str(own)}), 403)
        expect(member.get("/api/gestao/atividade"), 403)
        profile = expect(member.get("/api/minhas-carteiras"), 200).json()
        assert "general_admin" not in profile
        assert [entity["name"] for entity in profile["municipalities"][0]["entities"]] == ["Entidade da gestão"]
        expect(temporary.post("/api/sessao", json={"username": "fixture-admin-other", "password": password}), 204)
        expect(temporary.get(path), 403)
        change("revoke", 409, group_id=str(foreign_group), assignment_id=assignment)
        change("revoke", group_id=group, assignment_id=assignment)
        assert expect(member.get("/api/minhas-carteiras"), 200).json()["municipalities"] == []
        remove = {"operation": "delete-account", **user, "admin_password": password}
        expect(admin.post(path, headers=browser_headers(admin), json=remove), 409)  # ainda ativa
        change("disable-account", **user)
        expect(member.get("/api/minhas-carteiras"), 401)
        expect(member.post("/api/sessao", json={"username": user["username"], "password": password}), 401)
        # Exclusão definitiva: some a conta e os dados dela; o mesmo usuário pode ser recriado.
        expect(member.post(path, headers=origin, json=remove), 403)
        expect(admin.post(path, headers=browser_headers(admin), json={**remove, "group_id": str(foreign_group)}), 409)
        expect(admin.post(path, headers=browser_headers(admin), json={k: v for k, v in remove.items() if k != "admin_password"}), 422)
        expect(admin.post(path, headers=browser_headers(admin), json={**remove, "admin_password": password + "x"}), 403)
        assert user["username"] in [row["username"] for row in expect(admin.get(path, params={"group_id": group}), 200).json()["users"]]
        expect(admin.post(path, headers=browser_headers(admin), json=remove), 204)
        assert user["username"] not in [row["username"] for row in expect(admin.get(path, params={"group_id": group}), 200).json()["users"]]
        with operator() as db:
            assert db.execute("SELECT count(*) FROM naap_auth.notice WHERE author_username = %s",
                              (user["username"],)).fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM naap_auth.alert WHERE username = %s",
                              (user["username"],)).fetchone() == (0,)
        expect(admin.post(path, headers=browser_headers(admin), json=remove), 409)
        change("create-account", **user, name="Conta recriada", password=password)
        with operator() as db:
            events = db.execute(
                "SELECT action FROM naap_portfolio.audit_event WHERE tenant_id = %s "
                "AND actor_service = (SELECT 'general-admin:' || account_id FROM naap_auth.credential WHERE username = %s)",
                (group, username),
            ).fetchall()
            assert sorted(action for action, in events) == sorted([
                "group.created", "account.created", "account.password_policy_changed", "municipality.created",
                "municipality.created", "entity.created", "entity.created",
                "assignment.created", "assignment.revoked", "account.disabled", "account.deleted", "account.created",
            ])
        expect(admin.delete("/api/sessao"), 204)
        expect(admin.get(path), 401)
    print("PASS: primeiro administrador sem carteira, gestão, limites de acesso, revogação e auditoria.")


GRAVATA = "99000001000101"  # CNPJs fictícios com dígitos válidos, sede semeada no cache como Gravatá-PE
GRAVATA_RESERVED = "99000002000148"
TUNNEL = "https://monitor.example.invalid"  # NAAP_TUNNEL_ORIGIN definido em verify.ps1


def verify_tunnel(settings, username, password):
    tunnel_settings = {**settings, "headers": {"Host": "monitor.example.invalid"}}
    with httpx.Client(**tunnel_settings) as tunnel, httpx.Client(**settings) as local:
        expect(tunnel.get("/api/saude"), 200)
        expect(tunnel.get("/api/saude", headers={"Host": "outro.example.invalid"}), 400)
        spa(tunnel, "/carteira")
        credentials = {"username": username, "password": password}
        expect(tunnel.post("/api/sessao", headers={"Origin": "http://monitor.example.invalid"}, json=credentials), 403)
        expect(tunnel.post("/api/sessao", headers={"Origin": "http://127.0.0.1:8010"}, json=credentials), 403)
        # Administrador geral pelo túnel sem e-mail liberado no Access: senha certa recebe o aviso para procurar a
        # administração; senha errada continua com a resposta genérica (não revela quem é administrador).
        barred = expect(tunnel.post("/api/sessao", headers={"Origin": TUNNEL}, json={"username": "fixture-general", "password": password}), 403)
        assert "administrador do sistema" in barred.json()["detail"], barred.text
        expect(tunnel.post("/api/sessao", headers={"Origin": TUNNEL}, json={"username": "fixture-general", "password": password + "x"}), 401)
        signed = expect(tunnel.post("/api/sessao", headers={"Origin": TUNNEL}, json=credentials), 204)
        cookie = signed.headers["set-cookie"].lower()
        assert cookie.startswith("naap_session=") and "; secure" in cookie and "httponly" in cookie
        session = {"Cookie": "naap_session=" + signed.cookies["naap_session"]}
        assert "general_admin" not in expect(tunnel.get("/api/minhas-carteiras", headers=session), 200).json()
        for path in ("/api/gestao", "/api/gestao/mapa", "/api/gestao/administradores", "/api/administracao"):
            expect(tunnel.get(path, headers=session), 404)
        expect(tunnel.get("/api/gestao/visao-geral", headers=session), 403)
        expect(tunnel.delete("/api/sessao", headers={**session, "Origin": TUNNEL}), 204)
        expect(tunnel.get("/api/minhas-carteiras", headers=session), 401)

        expect(local.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
        general = {"Cookie": "naap_general_session=" + local.cookies["naap_general_session"]}
        assert expect(local.get("/api/minhas-carteiras"), 200).json()["general_admin"]
        expect(tunnel.get("/api/minhas-carteiras", headers=general), 401)
        expect(tunnel.get("/api/sessao", headers=general), 401)
        expect(local.delete("/api/sessao"), 204)
    print("PASS: endereço do túnel aceita contadores com cookie Secure e não expõe administrador geral nem Gestão.")


PREFERENCES = "/api/perfil/notificacoes"
ORIGIN = {"Origin": "http://127.0.0.1:8010"}
SEARCH = {"start": "2026-12-01", "end": "2026-12-01", "modality": 6, "uf": "MA"}
NOTE_A = "/api/perfil/carteiras/0000001/anotacao?cnpj=00000000000101"


def browser_headers(client):
    session = expect(client.get("/api/sessao"), 200).json()
    return {**ORIGIN, "X-NAAP-Session": session["id"]}


def verify_password_change(settings, group, password):
    username = "fixture-first-access"
    new_password = secrets.token_urlsafe(24)
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as person, httpx.Client(**settings) as other:
        expect(admin.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "create-account", "group_id": str(group), "username": username,
            "name": "Primeiro acesso", "password": password}), 204)
        # Administrador geral troca a própria senha; as outras sessões dele são encerradas.
        with httpx.Client(**settings) as admin_other:
            expect(admin_other.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
            own = "/api/perfil/senha"
            expect(admin.post(own, headers=browser_headers(admin),
                              json={"current_password": "errada", "new_password": new_password}), 403)
            expect(admin.post(own, headers=browser_headers(admin),
                              json={"current_password": password, "new_password": new_password}), 204)
            expect(admin_other.get("/api/sessao"), 401)
            expect(admin.get("/api/gestao"), 200)
            expect(admin.post(own, headers=browser_headers(admin),
                              json={"current_password": new_password, "new_password": password}), 204)
        for client in (person, other):
            expect(client.post("/api/sessao", json={"username": username, "password": password}), 204)
        assert expect(person.get("/api/minhas-carteiras"), 200).json()["must_change_password"] is True
        # Senha provisória vale no servidor: até a troca, só conferir a sessão, trocar a senha e sair.
        expect(person.get("/api/sessao"), 200)
        for blocked in ("/api/avisos", "/api/pessoas", "/api/ferramentas", "/api/perfil/notificacoes"):
            denied = expect(person.get(blocked), 403)
            assert denied.headers.get("x-naap-password-change") == "1", blocked
        expect(person.post("/api/presenca", headers=browser_headers(person), json={"active": True}), 403)
        path = "/api/perfil/senha"
        expect(person.post(path, json={"current_password": password, "new_password": new_password}, headers=ORIGIN), 409)
        headers = browser_headers(person)
        expect(person.post(path, headers={**headers, "Origin": "https://example.invalid"},
                           json={"current_password": password, "new_password": new_password}), 403)
        expect(person.post(path, headers=headers, json={"current_password": "errada", "new_password": new_password}), 403)
        expect(person.post(path, headers=headers, json={"current_password": password, "new_password": "curta"}), 422)
        expect(person.post(path, headers=headers, json={"current_password": password, "new_password": password}), 422)
        expect(person.post(path, headers=headers, json={"current_password": password, "new_password": new_password}), 204)
        assert "must_change_password" not in expect(person.get("/api/minhas-carteiras"), 200).json()
        expect(person.get("/api/avisos"), 200)
        # Fora da senha provisória, só a administração define senha de contador e líder.
        expect(person.post(path, headers=headers, json={"current_password": new_password, "new_password": password}), 403)
        expect(other.get("/api/sessao"), 401)
        # Senha inicial sem troca obrigatória: vale até a administração definir outra.
        fixed = "fixture-fixed-password"
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "create-account", "group_id": str(group), "username": fixed,
            "name": "Senha fixa", "password": password, "change_on_login": False}), 204)
        expect(other.post("/api/sessao", json={"username": fixed, "password": password}), 204)
        assert "must_change_password" not in expect(other.get("/api/minhas-carteiras"), 200).json()
        expect(other.post(path, headers=browser_headers(other),
                          json={"current_password": password, "new_password": new_password}), 403)
        expect(other.delete("/api/sessao", headers=ORIGIN), 204)
        expect(person.delete("/api/sessao", headers=ORIGIN), 204)
        expect(person.post("/api/sessao", json={"username": username, "password": password}), 401)
        expect(person.post("/api/sessao", json={"username": username, "password": new_password}), 204)

        # Painel de acesso do administrador: redefine a senha e decide sobre a troca no próximo login.
        def directory_flag():
            users = expect(admin.get("/api/gestao", params={"group_id": str(group)}), 200).json()["users"]
            return next(row for row in users if row["username"] == username)["change_on_login"]

        assert directory_flag() is False
        reset = {"operation": "set-password", "group_id": str(group), "username": username}
        expect(person.post("/api/gestao", headers=browser_headers(person), json={**reset, "password": password}), 403)
        expect(admin.post("/api/gestao", headers=ORIGIN, json={**reset, "password": password}), 409)
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={**reset, "password": "curta"}), 422)
        expect(admin.post("/api/gestao", headers=browser_headers(admin),
                          json={**reset, "username": "fixture-general", "password": password}), 409)
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={**reset, "change_on_login": True}), 204)
        assert directory_flag() is True
        expect(person.get("/api/sessao"), 200)
        expect(admin.post("/api/gestao", headers=browser_headers(admin),
                          json={**reset, "password": password, "change_on_login": False}), 204)
        assert directory_flag() is False
        expect(person.get("/api/sessao"), 401)
        expect(person.post("/api/sessao", json={"username": username, "password": new_password}), 401)
        expect(person.post("/api/sessao", json={"username": username, "password": password}), 204)
        assert "must_change_password" not in expect(person.get("/api/minhas-carteiras"), 200).json()
    with operator() as db:
        assert db.execute("SELECT count(*) FROM naap_portfolio.audit_event WHERE action = 'account.password_changed'"
                          ).fetchone() == (3,)
        # Conta com senha provisória liberada pela administração em verify_general_admin: 1 evento a mais.
        assert db.execute("SELECT count(*) FROM naap_portfolio.audit_event WHERE action IN "
                          "('account.password_set_by_admin', 'account.password_policy_changed')").fetchone() == (3,)
    print("PASS: troca da própria senha, senha provisória obrigatória, painel de acesso do administrador e sessões.")


def verify_staff_roles(settings, group, foreign_group, password):
    management = "/api/gestao"
    administrators = management + "/administradores"
    team = "/api/perfil/equipe"
    owner = "fixture-general"
    deputy = "fixture-deputy"
    leader = "fixture-leader"
    colleague = "fixture-team-member"
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as other_admin, \
            httpx.Client(**settings) as lead, httpx.Client(**settings) as accountant:
        def login(client, name, status=204):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), status)

        def change(client, path, status=204, **payload):
            return expect(client.post(path, json=payload, headers=browser_headers(client)), status)

        expect(lead.get(team), 401)
        expect(admin.get(administrators), 401)
        login(admin, owner)
        login(accountant, "fixture-a")
        expect(accountant.get("/api/perfil/equipe/relatorio"), 403)
        expect(accountant.get(team, headers=browser_headers(accountant)), 403)
        expect(accountant.get(administrators, headers=browser_headers(accountant)), 403)
        expect(admin.get(administrators), 409)
        second = {"operation": "create-administrator", "username": deputy, "name": "Segunda administração",
                  "password": password, "change_on_login": False}
        expect(admin.post(administrators, json=second, headers=ORIGIN), 409)
        expect(admin.post(administrators, json=second, headers={**browser_headers(admin), "Origin": "https://example.invalid"}), 403)
        change(accountant, administrators, 403, **second)
        change(admin, administrators, **second)
        change(admin, administrators, 409, **second)
        login(other_admin, deputy)
        expect(other_admin.get("/api/gestao/visao-geral"), 200)
        active = expect(other_admin.get(administrators, headers=browser_headers(other_admin)), 200).json()
        assert {row["username"] for row in active if row["enabled"]} == {owner, deputy}
        assert [row["username"] for row in active if row["current"]] == [deputy]
        change(other_admin, administrators, 409, operation="revoke-administrator", username=deputy)

        for name, display, role in ((leader, "Líder de teste", "team-lead"), (colleague, "Pessoa com carteira", "accountant")):
            change(other_admin, management, operation="create-account", group_id=group, username=name,
                   name=display, password=password, role=role, change_on_login=False)
        change(other_admin, management, operation="assign", group_id=group, username=colleague,
               ibge="0000001", cnpj="00000000000102")
        login(lead, leader)
        assert expect(lead.get("/api/minhas-carteiras"), 200).json()["team_lead"]
        assert expect(lead.get("/api/perfil/equipe/relatorio"), 200).json()["members"]
        expect(lead.get("/api/gestao/visao-geral"), 403)
        expect(lead.get(team), 409)
        change(lead, management, 403, operation="set-role", group_id=group, username=colleague, role="team-lead")
        directory = expect(lead.get(team, params={"group_id": foreign_group}, headers=browser_headers(lead)), 200).json()
        assert directory == {"group": "Grupo A de teste", "members": [
            {"name": "Contador A", "lead": False, "clients": []},
            {"name": "Pessoa com carteira", "lead": False, "clients": [
                {"city": "Prefeitura A", "entity": "Entidade A reservada"},
            ]},
        ]}
        expect(lead.get(NOTE_A.replace("00000000000101", "00000000000102"), headers=browser_headers(lead)), 404)
        change(admin, management, 409, operation="set-role", group_id=foreign_group, username=leader, role="accountant")
        change(admin, management, operation="set-role", group_id=group, username=leader, role="accountant")
        expect(lead.get(team, headers=browser_headers(lead)), 403)
        expect(lead.get("/api/perfil/equipe/relatorio"), 403)
        change(admin, management, operation="set-role", group_id=group, username=colleague, role="team-lead")
        users = expect(admin.get(management, params={"group_id": group}), 200).json()["users"]
        assert next(row for row in users if row["username"] == colleague)["role"] == "team-lead"
        group_map = expect(admin.get(management + "/mapa"), 200).json()
        mapped = next(row for row in group_map if row["id"] == str(group))
        member = next(row for row in mapped["members"] if row["username"] == colleague)
        assert member["lead"] and member["clients"] == [{"city": "Prefeitura A", "entity": "Entidade A reservada"}]
        assert all(row["username"] != owner for entry in group_map for row in entry["members"])
        expect(lead.get(management + "/mapa"), 403)
        expect(accountant.get(management + "/mapa"), 403)

        change(admin, administrators, operation="revoke-administrator", username=deputy)
        expect(other_admin.get("/api/sessao"), 401)
        login(other_admin, deputy, 401)
        change(admin, administrators, 409, operation="revoke-administrator", username=owner)
        with operator() as db:
            assert db.execute("SELECT count(*) FROM naap_auth.credential WHERE general_admin AND enabled").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM naap_auth.general_session WHERE username = %s", (deputy,)).fetchone() == (0,)
            actions = db.execute("SELECT action FROM naap_portfolio.audit_event WHERE action IN "
                                 "('general_admin.revoked', 'team_lead.granted', 'team_lead.revoked')").fetchall()
            assert sorted(action for action, in actions) == ["general_admin.revoked", "team_lead.granted", "team_lead.granted", "team_lead.revoked"]
        try:
            with operator() as db:
                as_operator(db, "disable", username=owner)
        except ValueError:
            pass
        else:
            raise AssertionError("A CLI de contador desativou o último administrador.")

        with httpx.Client(**settings) as one, httpx.Client(**settings) as two, ThreadPoolExecutor(2) as pool:
            first, second = "fixture-admin-race-a", "fixture-admin-race-b"
            for client, name in ((one, first), (two, second)):
                change(admin, administrators, operation="create-administrator", username=name, name=name, password=password,
                       change_on_login=False)
                login(client, name)
            participants = [(one, second, browser_headers(one)), (two, first, browser_headers(two))]
            attempts = [
                pool.submit(client.post, administrators, headers=headers,
                            json={"operation": "revoke-administrator", "username": target})
                for client, target, headers in participants
            ]
            assert sorted(attempt.result().status_code for attempt in attempts) == [204, 403]
            directory = expect(admin.get(administrators, headers=browser_headers(admin)), 200).json()
            survivors = {row["username"] for row in directory if row["enabled"]}
            assert owner in survivors and len(survivors) == 2
            change(admin, administrators, operation="revoke-administrator", username=(survivors - {owner}).pop())
    print("PASS: administradores nominais, revogação, última conta, liderança e isolamento de equipe.")


def verify_portfolio_notes(owner, colleague, other_group):
    headers = browser_headers(owner)

    def body(response):
        data = response.json()
        assert data.pop("editable") is True, data
        return data

    empty = {"content": "", "revision": 0}
    assert body(expect(owner.get(NOTE_A, headers=headers), 200)) == empty
    expect(owner.get(NOTE_A), 409)
    expect(owner.get(NOTE_A.replace("00000000000101", "00000000000102"), headers=headers), 404)
    expect(owner.get(NOTE_A.split("?")[0], headers=headers), 404)
    expect(owner.put(NOTE_A, headers={**headers, "Origin": "https://example.invalid"}, json=empty), 403)
    expect(owner.put(NOTE_A, headers=headers, json={**empty, "content": "x" * 2001}), 422)
    expect(owner.put(NOTE_A, headers=headers, json={**empty, "content": "x\u0000"}), 422)
    first = {"content": "Anotação de teste da primeira conta", "revision": 0}
    saved = {**first, "revision": 1}
    assert body(expect(owner.put(NOTE_A, headers=headers, json=first), 200)) == saved
    expect(owner.put(NOTE_A, headers=headers, json={**first, "content": "Criada em outra tela"}), 409)
    assert body(expect(owner.get(NOTE_A, headers=headers), 200)) == saved
    expect(other_group.get(NOTE_A, headers=browser_headers(other_group)), 404)
    colleague_headers = browser_headers(colleague)
    assert body(expect(colleague.get(NOTE_A, headers=colleague_headers), 200)) == empty
    expect(colleague.put(NOTE_A, headers=colleague_headers, json={**empty, "content": "Outra conta"}), 200)
    city = NOTE_A.split("?")[0]
    assert body(expect(colleague.get(city, headers=colleague_headers), 200)) == empty
    municipal = {"content": "Anotação municipal", "revision": 1}
    assert body(expect(colleague.put(city, headers=colleague_headers, json={**municipal, "revision": 0}), 200)) == municipal
    assert body(expect(colleague.get(city, headers=colleague_headers), 200)) == municipal
    assert body(expect(owner.get(NOTE_A, headers=headers), 200)) == saved
    cleared = {"content": "", "revision": 2}
    assert body(expect(owner.put(NOTE_A, headers=headers, json={**cleared, "revision": 1}), 200)) == cleared
    expect(owner.put(NOTE_A, headers=headers, json=saved), 409)
    assert body(expect(owner.get(NOTE_A, headers=headers), 200)) == cleared
    with operator() as db:
        rows = db.execute("SELECT resource_key FROM naap_portfolio.audit_event "
                          "WHERE action = 'portfolio_note.updated'").fetchall()
        note_ids = {str(row[0]) for row in db.execute("SELECT note_id FROM naap_auth.portfolio_note")}
        assert len(rows) == 4 and {row[0] for row in rows} == note_ids
    try:
        with connect_api() as db:
            db.execute("SELECT content FROM naap_auth.portfolio_note")
    except psycopg.errors.InsufficientPrivilege:
        pass
    else:
        raise AssertionError("O papel da API leu a tabela de anotações diretamente.")
    print("PASS: anotações isoladas, escopo municipal e por entidade, proteção contra conflito de edição.")
DEFAULT_PREFERENCES = {"publications": True, "changes": True, "deadlines": True, "contracts": False,
                       "notices": True, "requests": True, "fiscal": True, "deadline_days": 2, "paused": False}
ALL_TOPICS = ["publications", "changes", "deadlines", "contracts", "notices", "requests"]


def preferences_of(client):
    data = expect(client.get(PREFERENCES), 200).json()
    assert set(data["channels"]) == {"email", "telegram", "slack", "whatsapp"}
    assert set(data["available"]) == set(data["channels"]) and "monitor" in data
    return data["preferences"]


def verify_preferences(client, other):
    assert preferences_of(client) == DEFAULT_PREFERENCES
    selected = {**DEFAULT_PREFERENCES, "contracts": True, "deadline_days": 5}
    body = {"preferences": selected, "channels": {
        "email": {"address": " Contador.A@Example.com ", "enabled": True, "topics": ["publications", "deadlines"]},
        "whatsapp": {"address": "(98) 99999-0000", "enabled": False, "topics": ALL_TOPICS},
        "telegram": {"address": "123456", "enabled": True, "topics": ALL_TOPICS},
    }}
    view = expect(client.get("/api/sessao"), 200).json()["id"]
    headers = {**ORIGIN, "X-NAAP-Session": view}
    expect(client.put(PREFERENCES, json=body), 403)
    expect(client.put(PREFERENCES, headers={"Origin": "https://example.invalid"}, json=body), 403)
    expect(client.put(PREFERENCES, headers=ORIGIN, json=body), 409)
    expect(client.put(PREFERENCES, headers=headers, json={**body, "username": "other-user"}), 422)
    expect(client.put(PREFERENCES, headers=headers,
                      json={**body, "preferences": {**selected, "changes": "true"}}), 422)
    expect(client.put(PREFERENCES, headers=headers,
                      json={**body, "preferences": {**selected, "deadline_days": 9}}), 422)
    for channel, address in (("email", "sem-arroba"), ("whatsapp", "abc"), ("slack", "canal geral")):
        invalid = {**body, "channels": {channel: {"address": address, "enabled": True, "topics": ALL_TOPICS}}}
        expect(client.put(PREFERENCES, headers=headers, json=invalid), 422)
    saved = expect(client.put(PREFERENCES, headers=headers, json=body), 200).json()
    assert saved["preferences"] == selected
    assert saved["channels"]["email"] == {**saved["channels"]["email"], "address": "contador.a@example.com",
                                          "enabled": True, "topics": ["publications", "deadlines"]}
    assert saved["channels"]["whatsapp"]["address"] == "5598999990000" and not saved["channels"]["whatsapp"]["enabled"]
    # O Telegram só recebe endereço pelo vínculo com o bot.
    assert saved["channels"]["telegram"]["address"] is None and not saved["channels"]["telegram"]["enabled"]
    assert preferences_of(client) == selected
    expect(client.post("/api/perfil/notificacoes/slack/teste", headers=headers), 503)

    # O monitor grava uma licitação nova do órgão da carteira: alerta no sino e envio por e-mail na fila.
    record = {"kind": "compra", "control": "00000000000101-1-000001/2026", "cnpj": "00000000000101",
              "ibge": "0000001", "title": "Aquisição de material de expediente", "status": "Divulgada no PNCP",
              "published": "2026-12-10T09:00:00-03:00", "updated": "2026-12-10T09:00:00-03:00",
              "deadline": None, "summary": "Pregão eletrônico · Material de expediente",
              "link": "https://pncp.gov.br/app/editais/00000000000101/2026/1", "snapshot": {"organization": "Entidade A"}}
    with operator() as db:
        raised = db.execute("SELECT naap_auth.notifier_ingest(%s)",
                            (Jsonb([{**record, "published": datetime.now(UTC).isoformat()}]),)).fetchone()[0]
        assert raised >= 1
        queued = db.execute(
            "SELECT d.channel FROM naap_auth.alert_delivery AS d JOIN naap_auth.alert AS a USING (alert_id) "
            "WHERE a.dedupe_key = 'pub:' || %s AND d.status = 'pending'", (record["control"],)).fetchall()
        assert ("email",) in queued and ("whatsapp",) not in queued
    alerts = expect(client.get("/api/alertas"), 200).json()
    assert alerts["unread"] >= 1 and alerts["items"][0]["title"].startswith("Nova licitação · Entidade A")
    expect(client.post("/api/alertas/lidos"), 403)
    assert expect(client.post("/api/alertas/lidos", headers=headers), 200).json()["unread"] == 0
    # O colega atende o município inteiro e também recebe o alerta da entidade.
    assert any(item["title"] == alerts["items"][0]["title"] for item in expect(other.get("/api/alertas"), 200).json()["items"])

    expect(other.put(PREFERENCES, headers=headers, json=body), 409)
    expect(other.get("/api/minhas-carteiras", headers=headers), 409)
    assert preferences_of(other) == DEFAULT_PREFERENCES
    return selected


def verify_bid_review(client, colleague, outsider):
    """Ficha de pontos de atenção da licitação gravada pelo monitor em verify_preferences."""
    path = "/api/licitacoes/ficha/00000000000101/2026/1"
    # A ficha consulta o PNCP ao vivo (teto de 15 s no servidor); com o PNCP lento ou fora, sai só com os dados do monitor.
    slow = 30
    spa(client, "/licitacoes/ficha/00000000000101/2026/1")
    expect(client.get("/api/licitacoes/ficha/0000000000010/2026/1"), 422)
    expect(client.get("/api/licitacoes/ficha/00000000000101/1999/1"), 422)
    data = expect(client.get(path, timeout=slow), 200).json()
    assert data["purchase"]["control"] == "00000000000101-1-000001/2026" and data["sources"]["monitor"] is True
    assert data["clients"] == ["Entidade A"] and set(data["counts"]) == {"alerta", "atencao", "indisponivel", "ok"}
    assert any(item["title"] == "Valor estimado não informado" for item in data["points"])
    assert data["purchase"]["portal_url"] == "https://pncp.gov.br/app/editais/00000000000101/2026/1"
    # Os dados do PNCP são públicos: quem não atende o órgão vê a ficha, sem clientes da carteira.
    assert expect(colleague.get(path, timeout=slow), 200).json()["clients"] == ["Entidade A"]
    assert expect(outsider.get(path, timeout=slow), 200).json()["clients"] == []
    print("PASS: ficha de pontos de atenção da licitação (rota, validação e carteira).")


def verify_backup(settings, password):
    import gzip
    import json

    path = "/api/gestao/backups"
    compare = ("SELECT (naap_auth.backup_snapshot() -> 'tables') - 'naap_portfolio.audit_event'::text")
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as member:
        expect(admin.get(path), 401)
        expect(member.post("/api/sessao", json={"username": "fixture-a", "password": password}), 204)
        expect(member.get(path), 403)
        expect(admin.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
        headers = browser_headers(admin)
        listing = expect(admin.get(path), 200).json()
        assert listing["schema_version"] >= 17
        assert listing["settings"] == {"enabled": True, "hour": 2, "keep": 14, "updated_at": None}
        spa(admin, "/gestao/backup")
        expect(admin.post(path, json={}), 403)
        expect(admin.post(path, headers=ORIGIN, json={}), 409)
        expect(admin.post(path, headers=headers, json={"note": "x" * 201}), 422)
        with operator() as db:
            before = db.execute(compare).fetchone()[0]
            alerts = db.execute("SELECT count(*) FROM naap_auth.alert").fetchone()[0]
        created = expect(admin.post(path, headers=headers, json={"note": "Antes da migração"}), 201).json()
        assert created["kind"] == "manual" and created["note"] == "Antes da migração" and created["compatible"]
        assert created["summary"]["people"] >= 3 and created["summary"]["groups"] >= 2
        assert created["author"] == "Administração nominal"

        file = expect(admin.get(f"{path}/{created['id']}/arquivo", headers=headers), 200)
        assert file.headers["content-type"] == "application/gzip"
        assert "attachment" in file.headers["content-disposition"]
        payload = json.loads(gzip.decompress(file.content))
        assert payload["format"] == "naap-monitor-backup" and "naap_auth.credential" in payload["tables"]
        assert "naap_auth.session" not in payload["tables"] and "naap_auth.backup" not in payload["tables"]

        # Mudanças depois da cópia: grupo novo e conta desativada.
        expect(admin.post("/api/gestao", headers=ORIGIN, json={"operation": "create-group", "name": "Grupo pós-cópia"}), 204)
        with operator() as db:
            as_operator(db, "disable", username="fixture-b")
            assert db.execute(compare).fetchone()[0] != before

        upload = {**headers, "Content-Type": "application/gzip"}
        expect(admin.post(f"{path}/enviar", headers=upload, content=b"nada"), 422)
        expect(admin.post(f"{path}/enviar", headers=upload, content=gzip.compress(b"[1]")), 422)
        expect(admin.post(f"{path}/enviar", headers=upload, content=json.dumps({"format": "outro"}).encode()), 422)
        future = gzip.compress(json.dumps({**payload, "schema_version": 999}).encode())
        future = expect(admin.post(f"{path}/enviar", headers=upload, content=future), 201).json()
        assert not future["compatible"]
        expect(admin.post(f"{path}/{future['id']}/restaurar", headers=headers, json={"confirm": "RESTAURAR"}), 409)
        sent = expect(admin.post(f"{path}/enviar", params={"note": "Arquivo baixado"}, headers=upload,
                                 content=file.content), 201).json()
        assert sent["kind"] == "uploaded" and sent["summary"] == created["summary"]
        assert sent["source_created_at"] and sent["restored_at"] is None

        expect(admin.post(f"{path}/{sent['id']}/restaurar", headers=headers, json={}), 422)
        expect(admin.post(f"{path}/{sent['id']}/restaurar", headers=headers, json={"confirm": "sim"}), 422)
        expect(member.post(f"{path}/{sent['id']}/restaurar", headers=ORIGIN, json={"confirm": "RESTAURAR"}), 403)
        restored = expect(admin.post(f"{path}/{sent['id']}/restaurar", headers=headers,
                                     json={"confirm": "RESTAURAR"}), 200).json()
        assert restored["session_kept"] and restored["summary"] == created["summary"]
        with operator() as db:
            assert db.execute(compare).fetchone()[0] == before
            assert db.execute("SELECT count(*) FROM naap_auth.alert").fetchone()[0] == alerts
            assert db.execute("SELECT count(*) FROM naap_auth.session").fetchone()[0] == 0
        assert "Grupo pós-cópia" not in {group["name"] for group in expect(admin.get("/api/gestao"), 200).json()}
        expect(member.get("/api/minhas-carteiras"), 401)

        listing = expect(admin.get(path), 200).json()
        safety = next(item for item in listing["backups"] if item["kind"] == "safety")
        assert next(item for item in listing["backups"] if item["id"] == sent["id"])["restored_by"] == "fixture-general"
        expect(admin.post(f"{path}/{safety['id']}/restaurar", headers=headers, json={"confirm": "RESTAURAR"}), 200)
        assert "Grupo pós-cópia" in {group["name"] for group in expect(admin.get("/api/gestao"), 200).json()}

        expect(admin.put(f"{path}/agenda", headers=headers, json={"enabled": True, "hour": 24, "keep": 7}), 422)
        expect(admin.put(f"{path}/agenda", headers=headers, json={"enabled": True, "hour": 0, "keep": 1}), 204)
        with operator() as db:
            db.execute("DELETE FROM naap_auth.backup WHERE kind = 'scheduled'")
        from backend.mvp.backup import run_scheduled
        assert run_scheduled() is not None and run_scheduled() is None
        expect(admin.put(f"{path}/agenda", headers=headers, json={"enabled": False, "hour": 2, "keep": 14}), 204)
        assert expect(admin.get(path), 200).json()["settings"]["enabled"] is False

        expect(admin.delete(f"{path}/{future['id']}", headers=headers), 204)
        expect(admin.delete(f"{path}/{future['id']}", headers=headers), 404)
        expect(admin.get(f"{path}/{future['id']}/arquivo", headers=headers), 404)
        for sql in ("SELECT naap_auth.general_admin_backups(NULL)", "SELECT naap_auth.backup_scheduled_run()"):
            try:
                with connect_api() as db:
                    db.execute(sql)
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("O papel comum acessou as cópias de segurança")
    print("PASS: cópia de segurança, download, envio, restauração com cópia prévia, agenda e permissões.")


def verify_suggestions(settings, tenant, stored, password):
    """Sugestões: autor envia com anexos, Gestão prioriza e muda status, autor recebe no sino; isolamento."""
    path = "/api/sugestoes"
    board = "/api/gestao/sugestoes"
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    data = {"kind": "nova_ferramenta", "area": "Análise de balanços", "title": "Limite de pessoal por quadrimestre",
            "problem": "Confiro o limite da LRF de cada cliente manualmente todo quadrimestre.",
            "current_process": "Baixo o RREO e calculo numa planilha.", "expected": "Mostrar o percentual e avisar.",
            "examples": "", "rules": "LRF art. 20", "frequency": "mensal", "reach": "todos", "impact": "alto"}
    with operator() as db:
        as_operator(db, "account", stored, tenant=tenant, username="fixture-suggestion-peer", name="Colega da sugestão")
    with httpx.Client(**settings) as author, httpx.Client(**settings) as other, httpx.Client(**settings) as admin:
        expect(author.get(path), 401)
        expect(author.post("/api/sessao", json={"username": "fixture-a", "password": password}), 204)
        expect(other.post("/api/sessao", json={"username": "fixture-suggestion-peer", "password": password}), 204)
        expect(admin.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
        spa(author, "/sugestoes")
        spa(admin, "/gestao/sugestoes")
        headers = browser_headers(author)
        expect(author.post(path, json=data), 403)
        expect(author.post(path, headers=headers, json={**data, "problem": "curto"}), 422)
        expect(author.post(path, headers=headers, json={**data, "impact": "enorme"}), 422)
        expect(author.post(path, headers=headers, json={**data, "extra": 1}), 422)
        created = expect(author.post(path, headers=headers, json=data), 201).json()
        assert created["status"] == "nova" and created["number"] >= 1 and created["events"][0]["kind"] == "criada"
        item = f"{path}/{created['id']}"
        upload = {**headers, "Content-Type": "application/octet-stream"}
        expect(author.post(f"{item}/arquivos", params={"nome": "x.exe"}, headers=upload, content=b"MZ" + b"0" * 10), 415)
        expect(author.post(f"{item}/arquivos", params={"nome": "grande.png"}, headers=upload,
                           content=png + b"0" * (5 * 1024 * 1024)), 413)
        file = expect(author.post(f"{item}/arquivos", params={"nome": "print.png"}, headers=upload, content=png), 201).json()
        assert file["type"] == "png"
        expect(author.post(f"{item}/arquivos", params={"nome": "de novo.png"}, headers=upload, content=png), 409)
        image = expect(author.get(f"{item}/arquivos/{file['id']}"), 200)
        assert image.headers["content-type"] == "image/png" and image.content == png
        assert image.headers["content-disposition"].startswith("inline")

        # Ninguém além do autor e da Gestão vê a sugestão.
        assert expect(other.get(path), 200).json() == []
        expect(other.get(item), 404)
        expect(other.get(f"{item}/arquivos/{file['id']}"), 404)
        expect(other.post(f"{item}/comentarios", headers=browser_headers(other), json={"message": "oi"}), 404)
        expect(author.get(board), 403)
        expect(admin.get(path), 403)

        listing = expect(admin.get(board), 200).json()
        card = next(entry for entry in listing if entry["id"] == created["id"])
        assert card["unread"] and card["author"] == "Contador A" and card["files"] == 1 and card["priority"] is None
        admin_headers = browser_headers(admin)
        detail = expect(admin.get(f"{board}/{created['id']}"), 200).json()
        assert detail["admin_note"] == "" and len(detail["attachments"]) == 1
        assert not next(e for e in expect(admin.get(board), 200).json() if e["id"] == created["id"])["unread"]
        assert expect(admin.get(f"{board}/{created['id']}/arquivos/{file['id']}"), 200).content == png
        expect(admin.patch(f"{board}/{created['id']}", headers=admin_headers, json={"priority": "maxima"}), 422)
        expect(admin.patch(f"{board}/{created['id']}", headers=admin_headers, json={"message": "sem status"}), 422)
        triaged = expect(admin.patch(f"{board}/{created['id']}", headers=admin_headers,
                                     json={"priority": "alta", "complexity": "media", "admin_note": "Usar Siconfi"}), 200).json()
        assert triaged["priority"] == "alta" and triaged["complexity"] == "media" and triaged["status"] == "nova"
        assert "admin_note" not in expect(author.get(item), 200).json()
        assert not any(a["topic"] == "suggestions" for a in expect(author.get("/api/alertas"), 200).json()["items"])

        moved = expect(admin.patch(f"{board}/{created['id']}", headers=admin_headers,
                                   json={"status": "em_analise", "message": "Vou olhar esta semana."}), 200).json()
        assert moved["status"] == "em_analise" and moved["events"][-1]["to"] == "em_analise"
        expect(admin.post(f"{board}/{created['id']}/comentarios", headers=admin_headers,
                          json={"message": "Qual relatório do Siconfi?"}), 200)
        mine = expect(author.get(path), 200).json()[0]
        assert mine["unread"] and mine["status"] == "em_analise" and "priority" not in mine
        alerts = [a for a in expect(author.get("/api/alertas"), 200).json()["items"] if a["topic"] == "suggestions"]
        assert len(alerts) == 2 and all(a["link"] == "/sugestoes" and not a["read"] for a in alerts)
        seen = expect(author.get(item), 200).json()
        assert [e["kind"] for e in seen["events"]] == ["criada", "status", "comentario"]
        assert all(a["read"] for a in expect(author.get("/api/alertas"), 200).json()["items"] if a["topic"] == "suggestions")
        assert not expect(author.get(path), 200).json()[0]["unread"]
        expect(author.post(f"{item}/comentarios", headers=headers, json={"message": " "}), 422)
        expect(author.post(f"{item}/comentarios", headers=headers, json={"message": "O RREO anexo 1."}), 200)
        assert next(e for e in expect(admin.get(board), 200).json() if e["id"] == created["id"])["unread"]

        # Em análise o autor não pode mais excluir; encerrada não aceita anexos.
        expect(author.delete(item, headers=headers), 409)
        expect(admin.patch(f"{board}/{created['id']}", headers=admin_headers, json={"status": "entregue"}), 200)
        expect(author.post(f"{item}/arquivos", params={"nome": "outro.csv"}, headers=upload, content=b"a;b"), 409)
        expect(author.delete(f"{item}/arquivos/{file['id']}", headers=headers), 409)

        second = expect(author.post(path, headers=headers, json={**data, "title": "Desisti"}), 201).json()
        assert second["number"] == created["number"] + 1
        expect(author.delete(f"{path}/{second['id']}", headers=headers), 204)
        expect(author.get(f"{path}/{second['id']}"), 404)
        for sql in ("SELECT naap_auth.general_admin_suggestions(NULL)", "SELECT naap_auth.suggestion_json(NULL, true, true)"):
            try:
                with connect_api() as db:
                    db.execute(sql)
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("O papel comum acessou funções da Gestão nas sugestões")
    print("PASS: sugestões (envio guiado, anexos, isolamento, quadro da Gestão, status e sino do autor).")


def verify_routines(settings, tenant, stored, password):
    """Rotinas e POPs: biblioteca por alcance, execução, atribuição pelo líder, proposta de padrão e aprovação."""
    path = "/api/rotinas"
    checklist = {"kind": "checklist", "category": "fechamento_mensal", "title": "Fechamento da Prefeitura A",
                 "summary": "", "body": "", "reference": "Lei 4.320/1964", "scope": "pessoal",
                 "items": [{"text": "Conciliar bancos", "hint": ""}, {"text": "Enviar MSC", "hint": "Siconfi"}]}
    with operator() as db:
        as_operator(db, "account", stored, tenant=tenant, username="fixture-routine-lead", name="Líder das rotinas")
        db.execute("UPDATE naap_auth.credential SET team_lead = true WHERE username = 'fixture-routine-lead'")
    with httpx.Client(**settings) as person, httpx.Client(**settings) as lead, httpx.Client(**settings) as outsider, \
            httpx.Client(**settings) as admin:
        expect(person.get(path), 401)
        for client, name in ((person, "fixture-a"), (lead, "fixture-routine-lead"), (outsider, "fixture-b"),
                             (admin, "fixture-general")):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)
        spa(person, "/rotinas")
        spa(admin, "/gestao/rotinas")
        expect(admin.get(path), 403)
        expect(person.get("/api/gestao/rotinas"), 403)
        mine, boss, other = browser_headers(person), browser_headers(lead), browser_headers(outsider)

        library = expect(person.get(path), 200).json()
        seeds = [item for item in library["items"] if item["scope"] == "padrao"]
        assert len(seeds) >= 8 and library["team"] == [] and not library["lead"] and library["ai"] is False
        expect(person.post(f"{path}/itens", json=checklist), 403)
        expect(person.post(f"{path}/itens", headers=mine, json={**checklist, "items": []}), 422)
        expect(person.post(f"{path}/itens", headers=mine, json={**checklist, "kind": "faq", "body": " "}), 422)
        expect(person.post(f"{path}/itens", headers=mine, json={**checklist, "extra": 1}), 422)
        # Contador não publica para o grupo.
        expect(person.post(f"{path}/itens", headers=mine, json={**checklist, "scope": "grupo"}), 403)
        own = expect(person.post(f"{path}/itens", headers=mine, json=checklist), 201).json()
        assert own["scope"] == "pessoal" and own["editable"] and len({step["id"] for step in own["items"]}) == 2
        expect(lead.get(f"{path}/itens/{own['id']}"), 404)
        expect(outsider.get(f"{path}/itens/{own['id']}"), 404)

        # Líder publica no grupo; o contador vê, o outro grupo não.
        group_item = expect(lead.post(f"{path}/itens", headers=boss, json={**checklist, "scope": "grupo",
                                                                          "title": "Conferência do grupo"}), 201).json()
        assert group_item["scope"] == "grupo"
        assert any(item["id"] == group_item["id"] for item in expect(person.get(path), 200).json()["items"])
        assert not any(item["id"] == group_item["id"] for item in expect(outsider.get(path), 200).json()["items"])
        seen = expect(person.get(f"{path}/itens/{group_item['id']}"), 200).json()
        assert not seen["editable"]
        expect(person.put(f"{path}/itens/{group_item['id']}", headers=mine,
                          json={**checklist, "scope": "grupo", "revision": 1}), 403)
        expect(lead.put(f"{path}/itens/{group_item['id']}", headers=boss,
                        json={**checklist, "scope": "grupo", "revision": 9}), 409)
        edited = expect(lead.put(f"{path}/itens/{group_item['id']}", headers=boss,
                                 json={**checklist, "scope": "grupo", "title": "Conferência do grupo v2",
                                       "items": [*seen["items"], {"text": "Arquivar", "hint": ""}],
                                       "revision": 1}), 200).json()
        assert edited["revision"] == 2 and len(edited["items"]) == 3
        assert [step["id"] for step in edited["items"][:2]] == [step["id"] for step in seen["items"]]
        team = expect(lead.get(path), 200).json()["team"]
        assert {"fixture-a", "fixture-routine-lead"} <= {member["username"] for member in team}

        # Execução própria: marcar tudo conclui, desmarcar reabre.
        expect(person.post(f"{path}/execucoes", headers=mine, json={"routine": group_item["id"],
                                                                    "usernames": ["fixture-routine-lead"]}), 403)
        started = expect(person.post(f"{path}/execucoes", headers=mine,
                                     json={"routine": own["id"], "reference": "Prefeitura A · 11/2026"}), 201).json()
        run = started[0]
        assert run["status"] == "aberta" and run["total"] == 2 and run["assigned_by"] is None
        expect(outsider.patch(f"{path}/execucoes/{run['id']}", headers=other, json={"step": "x", "done": True}), 404)
        expect(person.patch(f"{path}/execucoes/{run['id']}", headers=mine, json={"step": "inexistente", "done": True}), 404)
        for step in run["items"]:
            run = expect(person.patch(f"{path}/execucoes/{run['id']}", headers=mine,
                                      json={"step": step["id"], "done": True, "note": "ok"}), 200).json()
        assert run["status"] == "concluida" and run["done"] == 2 and run["items"][0]["done_by"] == "Contador A"
        run = expect(person.patch(f"{path}/execucoes/{run['id']}", headers=mine,
                                  json={"step": run["items"][0]["id"], "done": False}), 200).json()
        assert run["status"] == "aberta" and run["completed_at"] is None and run["items"][0]["note"] == "ok"

        # Líder atribui: aviso no sino, número no menu, contador não exclui; outro grupo não recebe.
        expect(lead.post(f"{path}/execucoes", headers=boss, json={"routine": group_item["id"],
                                                                  "usernames": ["fixture-b"]}), 404)
        assigned = expect(lead.post(f"{path}/execucoes", headers=boss, json={
            "routine": group_item["id"], "reference": "Novembro", "due_on": "2026-12-20",
            "usernames": ["fixture-a"]}), 201).json()[0]
        assert assigned["assigned_by"] == "Líder das rotinas" and assigned["due_on"] == "2026-12-20"
        assert expect(person.get(f"{path}/resumo"), 200).json() == {"assigned_open": 1}
        alerts = [a for a in expect(person.get("/api/alertas"), 200).json()["items"] if a["topic"] == "routines"]
        assert len(alerts) == 1 and alerts[0]["link"] == "/rotinas"
        expect(person.delete(f"{path}/execucoes/{assigned['id']}", headers=mine), 403)
        runs = expect(lead.get(f"{path}/execucoes"), 200).json()
        assert any(item["id"] == assigned["id"] and item["owner"] == "Contador A" for item in runs["team"])
        assert expect(person.get(f"{path}/execucoes"), 200).json()["team"] is None
        expect(lead.delete(f"{path}/execucoes/{assigned['id']}", headers=boss), 204)
        assert not any(a["topic"] == "routines" for a in expect(person.get("/api/alertas"), 200).json()["items"])
        expect(person.delete(f"{path}/execucoes/{run['id']}", headers=mine), 204)

        # Proposta de padrão: só o líder, só item do grupo; a Gestão recusa com recado e depois aprova.
        expect(person.post(f"{path}/itens/{own['id']}/proposta", headers=mine, json={"proposed": True}), 403)
        own_lead = expect(lead.post(f"{path}/itens", headers=boss, json=checklist), 201).json()
        expect(lead.post(f"{path}/itens/{own_lead['id']}/proposta", headers=boss, json={"proposed": True}), 409)
        proposed = expect(lead.post(f"{path}/itens/{group_item['id']}/proposta", headers=boss,
                                    json={"proposed": True}), 200).json()
        assert proposed["proposal"] == "pendente"
        board = "/api/gestao/rotinas"
        listing = expect(admin.get(board), 200).json()
        assert next(item for item in listing if item["id"] == group_item["id"])["group"] == "Grupo A de teste"
        admin_headers = browser_headers(admin)
        expect(admin.post(f"{board}/{group_item['id']}", headers=admin_headers, json={"decision": "recusar"}), 422)
        expect(admin.post(f"{board}/{group_item['id']}", headers=admin_headers, json={"decision": "retirar"}), 409)
        refused = expect(admin.post(f"{board}/{group_item['id']}", headers=admin_headers,
                                    json={"decision": "recusar", "note": "Inclua o prazo do TCE."}), 200).json()
        assert refused["proposal"] == "recusada" and refused["scope"] == "grupo"
        expect(lead.post(f"{path}/itens/{group_item['id']}/proposta", headers=boss, json={"proposed": True}), 200)
        approved = expect(admin.post(f"{board}/{group_item['id']}", headers=admin_headers,
                                     json={"decision": "aprovar", "note": ""}), 200).json()
        assert approved["scope"] == "padrao" and approved["proposal"] == "nenhuma"
        assert any(item["id"] == group_item["id"] for item in expect(outsider.get(path), 200).json()["items"])
        assert not expect(lead.get(f"{path}/itens/{group_item['id']}"), 200).json()["editable"]
        expect(lead.delete(f"{path}/itens/{group_item['id']}", headers=boss), 403)
        lead_alerts = [a for a in expect(lead.get("/api/alertas"), 200).json()["items"] if a["topic"] == "routines"]
        assert len(lead_alerts) == 2
        expect(admin.post(f"{board}/{group_item['id']}", headers=admin_headers, json={"decision": "retirar"}), 200)
        assert not any(item["id"] == group_item["id"] for item in expect(outsider.get(path), 200).json()["items"])
        expect(lead.delete(f"{path}/itens/{group_item['id']}", headers=boss), 204)
        expect(person.get(f"{path}/itens/{group_item['id']}"), 404)

        # Sem chave da IA a pergunta devolve 503; o histórico começa vazio.
        expect(person.post(f"{path}/perguntas", headers=mine, json={"question": "Como inscrever restos a pagar?"}), 503)
        assert expect(person.get(f"{path}/perguntas"), 200).json() == {"mine": [], "team": None}
        assert expect(lead.get(f"{path}/perguntas"), 200).json()["team"] == []
        for sql in ("SELECT naap_auth.general_admin_routines(NULL)", "SELECT naap_auth.routine_run_items('[]')"):
            try:
                with connect_api() as db:
                    db.execute(sql)
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("O papel comum acessou funções internas das rotinas")
    print("PASS: rotinas (biblioteca por alcance, execução, atribuição com sino, proposta e aprovação de padrão).")


def verify_clients(settings, stored, password):
    # Ciclo de vida do cliente: arquivar (sai das carteiras e do monitor), reativar (volta a quem atendia)
    # e excluir definitivamente (só arquivado, com o nome digitado e a senha do administrador).
    path = "/api/gestao"
    impact = "/api/gestao/clientes/impacto"
    clients = "/api/minhas-carteiras/clientes"
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as city_member, \
            httpx.Client(**settings) as entity_member:
        expect(admin.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
        headers = browser_headers(admin)

        def change(operation, status=204, **fields):
            return expect(admin.post(path, headers=headers, json={"operation": operation, **fields}), status)

        change("create-group", name="Grupo de clientes")
        group = next(item["id"] for item in expect(admin.get(path), 200).json() if item["name"] == "Grupo de clientes")
        other = next(item["id"] for item in expect(admin.get(path), 200).json() if item["name"] == "Grupo B de teste")
        with operator() as db:
            db.execute("INSERT INTO naap_auth.cnpj_directory (cnpj, name, ibge_codes, source) VALUES "
                       "(%s, 'Prefeitura de Gravatá', ARRAY['2606408'], 'teste'), "
                       "(%s, 'Câmara de Gravatá', ARRAY['2606408'], 'teste') ON CONFLICT DO NOTHING",
                       (GRAVATA, GRAVATA_RESERVED))
            as_operator(db, "account", stored, tenant=group, username="fixture-client-city", name="Atende o município")
            as_operator(db, "account", stored, tenant=group, username="fixture-client-entity", name="Atende a entidade")
        change("create-municipality", group_id=group, ibge="2606408", name="Gravatá")
        change("create-entity", group_id=group, ibge="2606408", cnpj=GRAVATA, name="Prefeitura de Gravatá")
        change("create-entity", group_id=group, ibge="2606408", cnpj=GRAVATA_RESERVED, name="Câmara de Gravatá")
        change("assign", group_id=group, username="fixture-client-city", ibge="2606408", cnpj=None)
        change("assign", group_id=group, username="fixture-client-entity", ibge="2606408", cnpj=GRAVATA)
        with operator() as db:
            account = db.execute("SELECT account_id FROM naap_auth.credential WHERE username = 'fixture-client-entity'"
                                 ).fetchone()[0]
            db.execute("INSERT INTO naap_auth.portfolio_note (tenant_id, account_id, municipality_code, cnpj, content) "
                       "VALUES (%s, %s, '2606408', %s, 'Nota do cliente')", (group, account, GRAVATA))
            db.execute("INSERT INTO naap_auth.balance_analysis (tenant_id, account_id, municipality_code, cnpj, "
                       "client_name, fiscal_year) VALUES (%s, %s, '2606408', %s, 'Prefeitura de Gravatá · Gravatá', 2025)",
                       (group, account, GRAVATA))
            db.execute("INSERT INTO naap_auth.alert (username, topic, dedupe_key, title, client) VALUES "
                       "('fixture-client-entity', 'publications', 'teste:cliente:1', 'Nova licitação', "
                       "'Prefeitura de Gravatá'), "
                       "('fixture-client-city', 'publications', 'teste:cliente:2', 'Nova licitação', "
                       "'Órgão avulso · Gravatá')")
        expect(city_member.post("/api/sessao", json={"username": "fixture-client-city", "password": password}), 204)
        expect(entity_member.post("/api/sessao", json={"username": "fixture-client-entity", "password": password}), 204)

        def entities_of(client):
            cities = expect(client.get("/api/minhas-carteiras"), 200).json()["municipalities"]
            return sorted(entity["cnpj"] for city in cities for entity in city["entities"]) if cities else None

        assert entities_of(city_member) == sorted([GRAVATA, GRAVATA_RESERVED])
        entity = {"group_id": group, "ibge": "2606408", "cnpj": GRAVATA}
        city = {"group_id": group, "ibge": "2606408"}

        # Impacto antes de qualquer ação, sem vazar para outro grupo nem para contas comuns.
        expect(admin.get(impact, params={**entity, "group_id": other}), 404)
        expect(admin.get(impact, params={**entity, "cnpj": "00000000000101"}), 404)
        expect(entity_member.get(impact, params=entity), 403)
        seen = expect(admin.get(impact, params=entity), 200).json()
        assert seen["kind"] == "entity" and seen["name"] == "Prefeitura de Gravatá" and seen["archived_at"] is None
        assert sorted((p["username"], p["scope"]) for p in seen["people"]) == [
            ("fixture-client-city", "municipality"), ("fixture-client-entity", "entity")], seen
        assert (seen["notes"], seen["balances"], seen["alerts"], seen["assignment_history"]) == (1, 1, 1, 1), seen
        assert expect(admin.get(impact, params=city), 200).json()["alerts"] == 2

        # Excluir exige arquivar antes.
        remove = {"operation": "delete-client", **entity, "confirm_name": "Prefeitura de Gravatá",
                  "admin_password": password}
        expect(admin.post(path, headers=headers, json=remove), 409)

        # Arquivar a entidade: sai da carteira de quem a tinha e de quem atende o município inteiro.
        change("archive-client", **entity)
        change("archive-client", 409, **entity)
        assert entities_of(entity_member) is None
        assert entities_of(city_member) == [GRAVATA_RESERVED]
        directory = expect(admin.get(path, params={"group_id": group}), 200).json()
        assert [row["cnpj"] for row in directory["entities"]] == [GRAVATA_RESERVED]
        assert [row["cnpj"] for row in directory["archived"]["entities"]] == [GRAVATA]
        assert not any(row["cnpj"] == GRAVATA for row in directory["assignments"] if row["cnpj"])
        change("assign", 409, group_id=group, username="fixture-client-entity", ibge="2606408", cnpj=GRAVATA)
        response = expect(entity_member.post(clients, headers=browser_headers(entity_member),
                                             json={"ibge": "2606408", "cnpj": GRAVATA, "entity": "De novo"}), 409)
        assert "arquivado" in response.json()["detail"]
        with operator() as db:
            assert db.execute("SELECT count(*) FROM naap_auth.portfolio_watchers(%s, '2606408', '')",
                              (GRAVATA,)).fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM naap_auth.portfolio_watchers(%s, '2606408', '')",
                              (GRAVATA_RESERVED,)).fetchone() == (1,)
        archived = expect(admin.get(impact, params=entity), 200).json()
        assert archived["archived_at"] and [p["username"] for p in archived["people"]] == ["fixture-client-entity"]

        # Reativar devolve a quem atendia no momento do arquivamento.
        change("restore-client", **entity)
        assert entities_of(entity_member) == [GRAVATA]
        assert entities_of(city_member) == sorted([GRAVATA, GRAVATA_RESERVED])

        # Arquivar o município leva as entidades junto; reativar uma entidade isolada é recusado.
        change("archive-client", **city)
        assert entities_of(city_member) is None and entities_of(entity_member) is None
        directory = expect(admin.get(path, params={"group_id": group}), 200).json()
        assert directory["municipalities"] == [] and directory["entities"] == []
        assert [row["ibge"] for row in directory["archived"]["municipalities"]] == ["2606408"]
        assert directory["archived"]["entities"] == []
        response = change("restore-client", 409, **entity)
        assert "município" in response.json()["detail"]
        change("create-municipality", 409, group_id=group, ibge="2606408", name="Gravatá")
        response = expect(city_member.post(clients, headers=browser_headers(city_member),
                                           json={"ibge": "2606408", "city": "Gravatá"}), 409)
        assert "arquivado" in response.json()["detail"]
        overview = expect(admin.get("/api/gestao/visao-geral"), 200).json()
        assert next(g for g in overview["groups"] if g["id"] == group)["municipalities"] == 0

        # Exclusão definitiva: sessão do navegador, nome digitado e senha do administrador conferidos no servidor.
        remove = {"operation": "delete-client", **city, "cnpj": None, "confirm_name": "  gravatá ",
                  "admin_password": password}
        expect(admin.post(path, headers=ORIGIN, json=remove), 409)
        expect(entity_member.post(path, headers=browser_headers(entity_member), json=remove), 403)
        expect(admin.post(path, headers=headers, json={**remove, "group_id": other}), 404)
        expect(admin.post(path, headers=headers, json={**remove, "admin_password": password + "x"}), 403)
        response = expect(admin.post(path, headers=headers, json={**remove, "confirm_name": "Gravata"}), 422)
        assert "nome" in response.json()["detail"]
        expect(admin.post(path, headers=headers, json={k: v for k, v in remove.items() if k != "confirm_name"}), 422)
        expect(admin.post(path, headers=headers, json=remove), 204)
        expect(admin.get(impact, params=city), 404)
        with operator() as db:
            for sql in ("SELECT count(*) FROM naap_portfolio.municipality WHERE tenant_id = %s",
                        "SELECT count(*) FROM naap_portfolio.organization WHERE tenant_id = %s",
                        "SELECT count(*) FROM naap_portfolio.assignment WHERE tenant_id = %s",
                        "SELECT count(*) FROM naap_auth.portfolio_note WHERE tenant_id = %s",
                        "SELECT count(*) FROM naap_auth.balance_analysis WHERE tenant_id = %s"):
                assert db.execute(sql, (group,)).fetchone() == (0,), sql
            assert db.execute("SELECT count(*) FROM naap_auth.alert WHERE dedupe_key LIKE 'teste:cliente:%'"
                              ).fetchone() == (0,)
            events = [row[0] for row in db.execute(
                "SELECT action FROM naap_portfolio.audit_event WHERE tenant_id = %s AND action LIKE 'client.%%' "
                "ORDER BY occurred_at", (group,)).fetchall()]
            assert events == ["client.archived", "client.restored", "client.archived", "client.deleted"], events
            assert db.execute("SELECT resource_key FROM naap_portfolio.audit_event WHERE tenant_id = %s "
                              "AND action = 'client.deleted'", (group,)).fetchone() == ("2606408 Gravatá",)
        # O mesmo município pode ser cadastrado de novo, do zero.
        change("create-municipality", group_id=group, ibge="2606408", name="Gravatá")
        spa(admin, "/gestao/estrutura")
    print("PASS: arquivar, reativar e excluir clientes com impacto, senha do administrador e auditoria.")


def synthetic_bf_pdf(entity="MUNICIPIO DE TESTE"):
    """Balanço Financeiro mínimo (texto posicionado), para testar a leitura sem o PDF real de um cliente."""
    items = [(60, 560, entity), (60, 545, "EXERCICIO 2025"), (60, 530, "BALANCO FINANCEIRO"),
             (60, 500, "ESPECIFICACAO"), (230, 500, "Nota"), (270, 500, "Exercicio Atual"),
             (350, 500, "Exercicio Anterior"),
             (440, 500, "ESPECIFICACAO"), (610, 500, "Nota"), (650, 500, "Exercicio Atual"),
             (730, 500, "Exercicio Anterior")]
    left = [(60, "RECEITA ORCAMENTARIA", "1.000,00", "900,00"), (70, "RECURSOS NAO VINCULADOS", "600,00", "500,00"),
            (70, "RECURSOS VINCULADOS (EXCETO AO RPPS)", "400,00", "400,00"),
            (60, "TRANSFERENCIAS FINANCEIRAS RECEBIDAS", "50,00", "40,00"),
            (60, "RECEBIMENTOS EXTRA-ORCAMENTARIOS", "30,00", "20,00"),
            (70, "INSCRICAO DE RESTOS A PAGAR", "30,00", "20,00"),
            (60, "SALDOS DO EXERC. ANTERIOR", "200,00", "150,00"), (60, "TOTAL", "1.280,00", "1.110,00")]
    right = [(440, "DESPESA ORCAMENTARIA", "950,00", "820,00"), (450, "RECURSOS NAO VINCULADOS", "550,00", "420,00"),
             (450, "RECURSOS VINCULADOS (EXCETO AO RPPS)", "400,00", "400,00"),
             (440, "TRANSFERENCIAS FINANCEIRAS CONCEDIDAS", "50,00", "40,00"),
             (440, "PAGAMENTOS EXTRA-ORCAMENTARIOS", "20,00", "50,00"),
             (450, "PAGAMENTOS DE RESTOS A PAGAR", "20,00", "50,00"),
             (440, "SALDOS P/O EXERC. SEGUINTE", "260,00", "200,00"), (440, "TOTAL", "1.280,00", "1.110,00")]
    for rows, base in ((left, 0), (right, 380)):
        for index, (x, label, now, before) in enumerate(rows):
            y = 480 - 14 * index
            items += [(x, y, label), (270 + base, y, now), (350 + base, y, before)]
    items += [(100, 300, "FULANO DE TAL"), (100, 288, "PREFEITO"), (500, 300, "BELTRANA DOS SANTOS"),
              (500, 288, "CONTADORA"), (500, 276, "CRC N 012345/O-1")]
    stream = "".join(f"BT /F1 7 Tf 1 0 0 1 {x} {y} Tm ({text}) Tj ET\n" for x, y, text in items).encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


def synthetic_team_pdf():
    """O mesmo modelo salvo em PDF: o marca-texto vira retângulo ciano atrás do texto."""
    lines = [(60, 780, "Nome do orgao ou entidade:", None), (60, 760, None, "Nome do orgao"),
             (60, 730, "NOTA 1 - RECEITA ORCAMENTARIA:", None),
             (60, 710, "No exercicio foi arrecadada a receita orcamentaria de", "R$ ..........")]
    stream = b""
    for x, y, text, mark in lines:
        if text:
            stream += f"BT /F1 10 Tf 1 0 0 1 {x} {y} Tm ({text}) Tj ET\n".encode()
        if mark:
            start = 302 if text else x  # o texto da linha termina em x = 298 (Helvetica 10)
            stream += f"0 1 1 rg {start - 1} {y - 3} {len(mark) * 6 + 2} 13 re f 0 0 0 rg\n".encode()
            stream += f"BT /F1 10 Tf 1 0 0 1 {start} {y} Tm ({mark}) Tj ET\n".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


def synthetic_team_docx():
    """Word mínimo com trechos grifados, como o modelo do time."""
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def run(text, mark=False):
        props = '<w:rPr><w:highlight w:val="cyan"/></w:rPr>' if mark else ""
        return f'<w:r>{props}<w:t xml:space="preserve">{text}</w:t></w:r>'

    def para(*runs):
        return "<w:p>" + "".join(runs) + "</w:p>"

    body = "".join([
        para(run("Nome do órgão ou entidade:")), para(run("Nome do órgão", True)),
        para(run("NOTA 1 – RECEITA ORÇAMENTÁRIA:")),
        para(run("No exercício foi arrecadada a receita orçamentária de "), run("R$ ...........", True)),
        para(run("OUTRAS INFORMAÇÕES:")), para(run("Observação: "), run("trecho sem regra .....", True)),
    ])
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n<w:document xmlns:w="{W}">'
                f"<w:body>{body}<w:sectPr/></w:body></w:document>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr("word/document.xml", document)
    return out.getvalue()


def synthetic_bf_docx(entity="MUNICIPIO DE TESTE"):
    """O mesmo Balanço Financeiro mínimo em Word (tabela), como alguns sistemas contábeis exportam."""
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    left = [(0, "RECEITA ORCAMENTARIA", "1.000,00", "900,00"), (1, "RECURSOS NAO VINCULADOS", "600,00", "500,00"),
            (1, "RECURSOS VINCULADOS (EXCETO AO RPPS)", "400,00", "400,00"),
            (0, "TRANSFERENCIAS FINANCEIRAS RECEBIDAS", "50,00", "40,00"),
            (0, "RECEBIMENTOS EXTRA-ORCAMENTARIOS", "30,00", "20,00"),
            (1, "INSCRICAO DE RESTOS A PAGAR", "30,00", "20,00"),
            (0, "SALDOS DO EXERC. ANTERIOR", "200,00", "150,00"), (0, "TOTAL", "1.280,00", "1.110,00")]
    right = [(0, "DESPESA ORCAMENTARIA", "950,00", "820,00"), (1, "RECURSOS NAO VINCULADOS", "550,00", "420,00"),
             (1, "RECURSOS VINCULADOS (EXCETO AO RPPS)", "400,00", "400,00"),
             (0, "TRANSFERENCIAS FINANCEIRAS CONCEDIDAS", "50,00", "40,00"),
             (0, "PAGAMENTOS EXTRA-ORCAMENTARIOS", "20,00", "50,00"),
             (1, "PAGAMENTOS DE RESTOS A PAGAR", "20,00", "50,00"),
             (0, "SALDOS P/O EXERC. SEGUINTE", "260,00", "200,00"), (0, "TOTAL", "1.280,00", "1.110,00")]

    def para(text, indent=0):
        spacing = '<w:spacing w:before="0" w:after="0"/>'
        return (f'<w:p><w:pPr>{spacing}<w:ind w:left="{indent * 240}"/></w:pPr>'
                f'<w:r><w:rPr><w:sz w:val="14"/></w:rPr><w:t xml:space="preserve">{text}</w:t></w:r></w:p>')

    def cell(text, width, indent=0):
        return f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/></w:tcPr>{para(text, indent)}</w:tc>'

    widths = (3600, 600, 1400, 1400) * 2
    header = ("ESPECIFICACAO", "Nota", "Exercicio Atual", "Exercicio Anterior") * 2
    rows = ["<w:tr>" + "".join(cell(text, width) for text, width in zip(header, widths)) + "</w:tr>"]
    for (li, ll, la, lb), (ri, rl, ra, rb) in zip(left, right):
        rows.append("<w:tr>" + cell(ll, 3600, li) + cell("", 600) + cell(la, 1400) + cell(lb, 1400)
                    + cell(rl, 3600, ri) + cell("", 600) + cell(ra, 1400) + cell(rb, 1400) + "</w:tr>")
    grid = "".join(f'<w:gridCol w:w="{width}"/>' for width in widths)
    table = f"<w:tbl><w:tblPr><w:tblW w:w=\"14000\" w:type=\"dxa\"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(rows)}</w:tbl>"
    body = (para(entity) + para("BALANCO FINANCEIRO") + para("EXERCICIO 2025") + table + para("") + para("")
            + para("FULANO DE TAL") + para("PREFEITO"))
    section = '<w:sectPr><w:pgSz w:w="16838" w:h="11906" w:orient="landscape"/><w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720"/></w:sectPr>'
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n<w:document xmlns:w="{W}">'
                f"<w:body>{body}{section}</w:body></w:document>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr("word/document.xml", document)
    return out.getvalue()


SYNTHETIC_RTF_TEMPLATE = (
    b"{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Arial;}}{\\colortbl;\\red0\\green255\\blue255;}\n"
    b"\\pard Nome do \\u243?rg\\u227?o ou entidade:\\par\n\\pard {\\highlight1 Nome do \\u243?rg\\u227?o}\\par\n"
    b"\\pard NOTA 1 \\endash  RECEITA OR\\u199?AMENT\\u193?RIA:\\par\n"
    b"\\pard No exerc\\u237?cio foi arrecadada a receita or\\u231?ament\\u225?ria de {\\highlight1 R$ ...........}\\par\n}")


def verify_balance_notes(settings, tenant, stored, password):
    """Notas explicativas (/api/notas) separadas da análise: valores puxados da análise, ficha, modelos, conferência,
    versões, exercício anterior e .docx. Também os valores digitados na análise sem IA (/api/balancos/{id}/valores)."""
    path, analyses = "/api/notas", "/api/balancos"
    with operator() as db:
        as_operator(db, "account", stored, tenant=tenant, username="fixture-notes", name="Contador das notas")
        as_operator(db, "municipality", tenant=tenant, ibge="0000004", name="Prefeitura das notas")
        as_operator(db, "assign", username="fixture-notes", ibge="0000004", cnpj=None)
        other = as_operator(db, "group", name="Grupo de fora das notas")
        as_operator(db, "account", stored, tenant=other, username="fixture-notes-out", name="Contador de outro grupo")
        db.execute("UPDATE naap_auth.tool_setting SET enabled = true "
                   "WHERE tool_key IN ('analise-balancos', 'notas-explicativas')")
    with httpx.Client(**settings) as person, httpx.Client(**settings) as outsider:
        for client, name in ((person, "fixture-notes"), (outsider, "fixture-notes-out")):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)
        mine = browser_headers(person)

        # Análise sem IA: valores digitados concluem a análise (modelo "regras").
        analysis = expect(person.post(analyses, headers=mine, json={"ibge": "0000004", "year": 2025}), 201).json()
        assert expect(person.get(analyses), 200).json()["usage"] == {"blocked": False}  # sem números de consumo
        expect(person.post(f"{analyses}/{analysis['id']}/arquivos", headers=mine, params={"nome": "bf.pdf", "tipo": "bf"},
                           content=synthetic_bf_pdf("PREFEITURA DAS NOTAS")), 201)
        values = {"patrimonial": {"caixa_equivalentes": 1000.0, "ativo_circulante": 1500.0,
                                  "passivo_circulante": 1200.0},
                  "orcamentario": {"receita_realizada": 900.0, "despesa_empenhada": 950.0,
                                   "receita_prevista_atualizada": 1000.0, "dotacao_atualizada": 1100.0}}
        previous = {"patrimonial": {"caixa_equivalentes": 800.0}}
        assert expect(person.get(f"{analyses}/{analysis['id']}/valores/apoio"), 200).json()["previous_analysis"] is None
        saved = expect(person.put(f"{analyses}/{analysis['id']}/valores", headers=mine,
                                  json={"values": values, "previous": previous}), 200).json()
        assert saved["status"] == "concluida"
        assert saved["extraction"]["anteriores"]["patrimonial"]["caixa_equivalentes"] == 800.0
        assert any(indicator["key"] == "liquidez_corrente" for indicator in saved["indicators"])
        expect(person.put(f"{analyses}/{analysis['id']}/valores", headers=mine, json={"values": values, "extra": 1}),
               422)
        expect(outsider.put(f"{analyses}/{analysis['id']}/valores", headers=browser_headers(outsider),
                            json={"values": values}), 404)

        # Abrir as notas do cliente e exercício: cria uma vez e puxa os valores da análise.
        expect(person.post(path, json={"ibge": "0000004", "year": 2025}), 403)
        expect(outsider.post(path, headers=browser_headers(outsider), json={"ibge": "0000004", "year": 2025}), 404)
        doc = expect(person.post(path, headers=mine, json={"ibge": "0000004", "year": 2025}), 200).json()
        assert doc["created"] and doc["amounts_source"] == "analise" and doc["source_analysis"] == analysis["id"]
        # O PDF do Balanço Financeiro enviado na análise já é lido nas notas, e as conferências aparecem dos dois lados.
        assert doc["has_bf"] and doc["sources"]["bf"]["file_name"] == "bf.pdf", doc.get("sources")
        linked = doc["support"]["linked"]
        assert linked["id"] == analysis["id"] and linked["status"] == "concluida" and linked["pdfs"] == 1
        assert linked["checks"]["total"] == len(saved["checks"])
        assert len(linked["checks"]["failed"]) == sum(check["status"] == "divergente" for check in saved["checks"])
        assert doc["values"]["valores"]["patrimonial"]["caixa_equivalentes"] == 1000.0
        assert doc["values"]["anteriores"]["patrimonial"]["caixa_equivalentes"] == 800.0
        support = doc["support"]
        assert support["analysis"]["id"] == analysis["id"] and support["previous"] is None
        suggested = [model["key"] for model in support["models"] if model["suggested"]]
        assert {"contexto", "base_preparacao", "caixa"} <= set(suggested), suggested
        assert any(field["key"] == "bp.caixa_equivalentes.anterior" for field in support["fields"])
        assert any(field["key"] == "info.lei_criacao" for field in support["fields"])
        again = expect(person.post(path, headers=mine, json={"ibge": "0000004", "year": 2025}), 200).json()
        assert again["id"] == doc["id"] and not again["created"]
        base = f"{path}/{doc['id']}"
        expect(person.delete(f"{base}/bf", headers=mine), 204)
        expect(outsider.post(f"{base}/bf/analise", headers=browser_headers(outsider)), 404)
        expect(person.post(f"{base}/bf/analise"), 403)
        assert expect(person.post(f"{base}/bf/analise", headers=mine), 200).json()["has_bf"]
        expect(person.delete(f"{base}/bf", headers=mine), 204)
        listed = expect(person.get(path), 200).json()["documents"]
        assert [item["id"] for item in listed] == [doc["id"]]
        assert expect(outsider.get(path), 200).json()["documents"] == []
        expect(outsider.get(base), 404)

        # Ficha da entidade: informações qualitativas que alimentam os campos {{info.*}}.
        expect(person.put(f"{base}/ficha", headers=mine, json={"profile": {"desconhecido": "x"}}), 422)
        profile = {"lei_criacao": "Lei Municipal nº 1/1990", "conformidade": "Nenhuma",
                   "eventos_subsequentes": "Não houve eventos subsequentes relevantes"}
        expect(person.put(f"{base}/ficha", headers=mine, json={"profile": profile}), 204)
        assert expect(person.get(base), 200).json()["profile"]["lei_criacao"] == "Lei Municipal nº 1/1990"

        # Modelos, prévia com campos resolvidos e conferência qualitativa.
        expect(person.post(f"{base}/modelos", headers=mine, json={"models": ["inexistente"], "revision": 0}), 422)
        done = expect(person.post(f"{base}/modelos", headers=mine,
                                  json={"models": ["contexto", "caixa", "orcamento"], "mode": "substituir",
                                        "revision": 0}), 200).json()
        assert [note["model"] for note in done["notes"]] == ["contexto", "caixa", "orcamento"]
        notes = done["notes"]
        shown = expect(person.post(f"{base}/previa", json={"notes": notes}), 200).json()
        context_text = " ".join(block.get("text", "") for block in shown["notes"][0]["blocks"])
        assert "Lei Municipal nº 1/1990" in context_text, context_text
        cash = " ".join(block.get("text", "") for block in shown["notes"][1]["blocks"])
        assert "R$ 800,00" in cash and "R$ 1.000,00" in cash and "25,0%" in cash, cash
        table = next(block for block in shown["notes"][1]["blocks"] if block["type"] == "table")
        assert table["columns"] == ["Descrição", "2025", "2024", "Variação"] and table["rows"][0][3] == "25,0%"
        budget = " ".join(block.get("text", "") for block in shown["notes"][2]["blocks"])
        assert "déficit orçamentário de R$ 50,00" in budget and "90,0% da previsão" in budget, budget
        review = {item["title"]: item for item in shown["review"]}
        assert review["Contexto operacional"]["status"] == "ok"
        assert review["Declaração de conformidade"]["status"] == "pendente"
        assert review["Eventos subsequentes"]["model"] == "eventos_subsequentes"
        assert review["Comparativo com o exercício anterior"]["status"] == "ok"
        odd = expect(person.post(f"{base}/previa", json={"notes": [
            {"title": "T", "text": "{{bp.estoques}} {{nada.disso}}\n[[tabela:xyz]]"}]}), 200).json()
        assert odd["missing"] == 3 and "[COMPLETAR: Estoques (2025)]" in odd["notes"][0]["blocks"][0]["text"]

        # Valores ajustados nas notas não mexem na análise; importar de novo volta ao que a análise tem.
        manual = expect(person.put(f"{base}/valores", headers=mine,
                                   json={"values": {"patrimonial": {"caixa_equivalentes": 2000.0}}}), 200).json()
        assert manual["amounts_source"] == "manual" and manual["values"]["valores"]["patrimonial"]["caixa_equivalentes"] == 2000.0
        assert expect(person.get(f"{analyses}/{analysis['id']}"), 200).json()["extraction"]["valores"]["patrimonial"][
            "caixa_equivalentes"] == 1000.0
        back = expect(person.post(f"{base}/valores/importar", headers=mine), 200).json()
        assert back["amounts_source"] == "analise" and back["values"]["valores"]["patrimonial"]["caixa_equivalentes"] == 1000.0

        # Histórico: cada troca de notas guarda a versão anterior.
        assert expect(person.get(f"{base}/versoes"), 200).json() == []
        revision = expect(person.get(base), 200).json()["notes_revision"]
        edited = [{**notes[0], "text": "Texto revisado {{entidade}}"}, *notes[1:]]
        expect(person.put(f"{base}/notas", headers=mine, json={"notes": edited, "revision": revision}), 200)
        history = expect(person.get(f"{base}/versoes"), 200).json()
        assert len(history) == 1 and history[0]["count"] == 3 and history[0]["titles"][0] == "Contexto operacional"
        old = expect(person.get(f"{base}/versoes/{history[0]['id']}"), 200).json()
        assert old["notes"] == notes
        expect(outsider.get(f"{base}/versoes/{history[0]['id']}"), 404)
        expect(person.post(f"{base}/modelos", headers=mine, json={"models": ["dfc"], "revision": revision}), 409)
        added = expect(person.post(f"{base}/modelos", headers=mine,
                                   json={"models": ["dfc", "dfc"], "revision": revision + 1}), 200).json()
        assert [note["title"] for note in added["notes"]][-1] == "Fluxos de caixa" and len(added["notes"]) == 4

        # Exportação para o Word.
        response = expect(person.get(f"{base}/notas.docx"), 200)
        assert response.headers["content-type"].startswith("application/vnd.openxmlformats")
        assert 'filename="notas-explicativas-prefeitura-das-notas-2025.docx"' in response.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            document = archive.read("word/document.xml").decode()
        assert "Texto revisado Prefeitura das notas" in document and "R$ 1.000,00" in document and "<w:tbl>" in document
        expect(outsider.get(f"{base}/notas.docx"), 404)

        # Exercício seguinte sem análise: herda a ficha, parte das notas de 2025 e não tem rascunho da IA.
        following = expect(person.post(path, headers=mine, json={"ibge": "0000004", "year": 2026}), 200).json()
        assert following["amounts_source"] is None and following["support"]["analysis"] is None
        assert following["profile"]["lei_criacao"] == "Lei Municipal nº 1/1990"
        assert following["support"]["previous"]["year"] == 2025 and following["support"]["previous"]["notes"] == 4
        assert following["support"]["previous"]["values"]["patrimonial"]["caixa_equivalentes"] == 1000.0
        later = f"{path}/{following['id']}"
        expect(person.post(f"{later}/partir", headers=mine, json={"origin": "ia", "revision": 0}), 404)
        expect(person.post(f"{later}/valores/importar", headers=mine), 404)
        carried = expect(person.post(f"{later}/partir", headers=mine,
                                     json={"origin": "anterior", "revision": 0}), 200).json()
        assert len(carried["notes"]) == 4 and carried["notes"][0]["text"] == "Texto revisado {{entidade}}"
        expect(outsider.post(f"{later}/partir", headers=browser_headers(outsider),
                             json={"origin": "anterior", "revision": 0}), 404)
        expect(person.get(f"{path}/{doc['id']}/notas.docx"), 200)

        # Ferramenta desligada pela administração.
        with operator() as db:
            db.execute("UPDATE naap_auth.tool_setting SET enabled = false WHERE tool_key = 'notas-explicativas'")
        expect(person.get(path), 403)
        with operator() as db:
            db.execute("UPDATE naap_auth.tool_setting SET enabled = true WHERE tool_key = 'notas-explicativas'")
        for item in (doc, following):
            expect(person.delete(f"{path}/{item['id']}", headers=mine), 204)
        expect(person.get(base), 404)
        expect(person.delete(f"{analyses}/{analysis['id']}", headers=mine), 204)
    print("PASS: notas explicativas próprias: valores da análise, ficha, modelos, conferência, versões e .docx.")


def verify_team_templates(settings, tenant, stored, password):
    """Modelo do time (Word com campos grifados) preenchido com o Balanço Financeiro em PDF lido sem IA (0033)."""
    templates, path = "/api/notas-modelos", "/api/notas"
    with operator() as db:
        as_operator(db, "account", stored, tenant=tenant, username="fixture-tpl", name="Autora do modelo")
        as_operator(db, "account", stored, tenant=tenant, username="fixture-tpl-peer", name="Colega do grupo")
        as_operator(db, "municipality", tenant=tenant, ibge="2699901", name="Vila Teste")
        as_operator(db, "assign", username="fixture-tpl", ibge="2699901", cnpj=None)
        other = as_operator(db, "group", name="Grupo de fora dos modelos")
        as_operator(db, "account", stored, tenant=other, username="fixture-tpl-out", name="Contador de fora")
    with httpx.Client(**settings) as author, httpx.Client(**settings) as peer, \
            httpx.Client(**settings) as outsider:
        for client, name in ((author, "fixture-tpl"), (peer, "fixture-tpl-peer"), (outsider, "fixture-tpl-out")):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)
        mine, theirs = browser_headers(author), browser_headers(peer)
        word = synthetic_team_docx()
        query = {"nome": "BF do time", "arquivo": "modelo.docx", "demonstrativo": "bf"}

        # Envio do modelo: campos grifados detectados e sugeridos; .docx, ou .doc/.odt/.rtf convertidos para .docx.
        expect(author.post(templates, params=query, content=word), 403)
        expect(author.post(templates, headers=mine, params={**query, "arquivo": "modelo.pdf"}, content=word), 415)
        expect(author.post(templates, headers=mine, params=query, content=b"PK\x03\x04nada"), 422)
        created = expect(author.post(templates, headers=mine, params=query, content=word), 201).json()
        assert [field["content"] for field in created["fields"]][:2] == [
            "{{info.nome_oficial}}", "{{bfa.receita_orcamentaria}}"], created["fields"]
        assert created["pending"] == 1 and created["can_edit"]
        listed = expect(peer.get(templates), 200).json()
        assert [item["id"] for item in listed["templates"]] == [created["id"]] and not listed["templates"][0]["can_edit"]
        assert any(item["key"] == "bfa.receita_orcamentaria" for item in listed["fields"])
        assert expect(outsider.get(templates), 200).json()["templates"] == []
        expect(outsider.get(f"{templates}/{created['id']}"), 404)
        item = f"{templates}/{created['id']}"
        assert expect(author.get(f"{item}/arquivo"), 200).content == word
        expect(author.post(templates, headers=mine, params={**query, "arquivo": "modelo.rtf"}, content=word), 415)
        converted = expect(author.post(templates, headers=mine, params={**query, "nome": "Modelo em RTF",
                                                                         "arquivo": "modelo.rtf"},
                                       content=SYNTHETIC_RTF_TEMPLATE), 201).json()
        assert converted["file_name"] == "modelo.docx", converted
        assert [field["content"] for field in converted["fields"]] == [
            "{{info.nome_oficial}}", "{{bfa.receita_orcamentaria}}"], converted["fields"]
        assert expect(author.get(f"{templates}/{converted['id']}/arquivo"), 200).content.startswith(b"PK")
        expect(author.delete(f"{templates}/{converted['id']}", headers=mine), 204)
        from_pdf = expect(author.post(templates, headers=mine, params={**query, "nome": "Modelo em PDF",
                                                                        "arquivo": "modelo.pdf"},
                                      content=synthetic_team_pdf()), 201).json()
        assert from_pdf["file_name"] == "modelo.docx", from_pdf
        assert [field["content"] for field in from_pdf["fields"]] == [
            "{{info.nome_oficial}}", "{{bfa.receita_orcamentaria}}"], from_pdf["fields"]
        expect(author.post(templates, headers=mine, params={**query, "arquivo": "modelo.pdf"},
                           content=b"%PDF-1.4\nlixo"), 422)
        expect(author.delete(f"{templates}/{from_pdf['id']}", headers=mine), 204)

        # Conferência dos campos: autora ou liderança; colega só usa.
        change = {"name": "BF do time", "statement": "bf",
                  "fields": [{"id": "c3", "content": "Saldo final {{bfa.saldo_seguinte}}", "reviewed": True}]}
        expect(peer.put(item, headers=theirs, json=change), 403)
        expect(peer.delete(item, headers=theirs), 403)
        saved = expect(author.put(item, headers=mine, json=change), 200).json()
        assert saved["pending"] == 0 and saved["fields"][2]["content"] == "Saldo final {{bfa.saldo_seguinte}}"
        assert saved["fields"][2]["placeholder"] == "trecho sem regra ....."

        # Fluxo direto: o relatório identifica cliente e exercício e abre as notas já com os valores lidos.
        report = {"arquivo": "bf.pdf"}
        expect(author.post(f"{path}/ler", params=report, content=synthetic_bf_pdf("MUNICIPIO DE VILA TESTE")), 403)
        unknown = expect(author.post(f"{path}/ler", headers=mine, params=report,
                                     content=synthetic_bf_pdf("CAMARA MUNICIPAL DE OUTRA CIDADE")), 200).json()
        assert not unknown["identified"] and unknown["header"]["exercicio"] == 2025 and unknown["reason"]
        expect(author.post(f"{path}/ler", headers=mine, params={**report, "cliente": "0000004"},
                           content=synthetic_bf_pdf()), 404)
        assert not expect(outsider.post(f"{path}/ler", headers=browser_headers(outsider), params=report,
                                        content=synthetic_bf_pdf("MUNICIPIO DE VILA TESTE")), 200).json()["identified"]

        # Fora da carteira: o município (IBGE) e a entidade vêm do relatório; Word também serve.
        expect(author.post(f"{path}/ler", headers=mine, params={"arquivo": "bf.xlsx"}, content=b"PK\x03\x04x"), 415)
        expect(author.post(f"{path}/ler", headers=mine, params={"arquivo": "bf.docx"}, content=b"%PDF-1.4\nlixo"), 422)
        camara = expect(author.post(f"{path}/ler", headers=mine, params={"arquivo": "bf.docx"},
                                    content=synthetic_bf_docx("CAMARA MUNICIPAL DE IPOJUCA")), 200).json()
        assert camara["identified"] and camara["created"] and camara["outside"], camara
        assert camara["municipality"] == "2607208" and camara["entity"] == "Camara Municipal de Ipojuca"
        assert camara["client"] == "Camara Municipal de Ipojuca - PE" and camara["cnpj"] is None
        assert camara["sources"]["bf"]["values"]["receita_orcamentaria"]["atual"] == 1000.0
        assert camara["support"]["profile_defaults"] == {"municipio": "Ipojuca", "uf": "PE",
                                                         "nome_oficial": "Camara Municipal de Ipojuca"}
        again = expect(author.post(f"{path}/ler", headers=mine, params=report,
                                   content=synthetic_bf_pdf("CAMARA MUNICIPAL DE IPOJUCA")), 200).json()
        assert again["id"] == camara["id"] and not again["created"]
        assert any(item["id"] == camara["id"] and item["outside"] for item in
                   expect(author.get(path), 200).json()["documents"])
        expect(outsider.get(f"{path}/{camara['id']}"), 404)
        twins = expect(author.post(f"{path}/ler", headers=mine, params=report,
                                   content=synthetic_bf_pdf("PREFEITURA MUNICIPAL DE BOM JESUS")), 200).json()
        assert not twins["identified"] and len(twins["options"]) == 5, twins
        assert {"key": "fora:2401701", "name": "Município de Bom Jesus - RN"}.items() <= twins["options"][1].items()
        expect(author.post(f"{path}/ler", headers=mine, params={**report, "cliente": "fora:0000000"},
                           content=synthetic_bf_pdf("PREFEITURA MUNICIPAL DE BOM JESUS")), 404)
        town = expect(author.post(f"{path}/ler", headers=mine, params={**report, "cliente": "fora:2401701"},
                                  content=synthetic_bf_pdf("PREFEITURA MUNICIPAL DE BOM JESUS")), 200).json()
        assert town["created"] and town["client"] == "Município de Bom Jesus - RN" and town["entity"] == ""
        assert town["support"]["profile_defaults"]["nome_oficial"] == "Município de Bom Jesus - RN"
        for extra in (camara, town):
            expect(author.delete(f"{path}/{extra['id']}", headers=mine), 204)
        opened = expect(author.post(f"{path}/ler", headers=mine, params=report,
                                    content=synthetic_bf_pdf("PREFEITURA DO MUNICIPIO DE VILA TESTE")), 200).json()
        assert opened["identified"] and opened["created"] and opened["municipality"] == "2699901"
        assert opened["year"] == 2025 and opened["has_bf"] and opened["cnpj"] is None
        assert set(opened["profile_added"]) == {"gestor_nome", "gestor_cargo", "contador_nome", "contador_crc"}
        chosen = expect(author.post(f"{path}/ler", headers=mine, params={**report, "cliente": "2699901"},
                                    content=synthetic_bf_pdf("CAMARA MUNICIPAL DE OUTRA CIDADE")), 200).json()
        assert chosen["id"] == opened["id"] and not chosen["created"]
        expect(author.delete(f"{path}/{opened['id']}/bf", headers=mine), 204)
        doc = expect(author.post(path, headers=mine, json={"ibge": "2699901", "year": 2025}), 200).json()
        assert doc["id"] == opened["id"] and not doc["has_bf"]
        base = f"{path}/{doc['id']}"
        assert doc["support"]["profile_defaults"] == {"municipio": "Vila Teste", "uf": "PE",
                                                      "nome_oficial": "Município de Vila Teste - PE"}
        fill = f"{base}/preencher/{created['id']}"
        before = expect(author.get(fill), 200).json()
        assert before["count"] == {"ok": 1, "completar": 2, "conferir": 0}, before["count"]
        assert [item["source"] for item in before["needs"]] == ["pdf", "pdf"], before["needs"]
        expect(author.post(f"{base}/bf", headers=mine, params={"arquivo": "bf.pdf"}, content=b"nada"), 415)
        expect(author.post(f"{base}/bf", headers=mine, params={"arquivo": "bf.pdf"}, content=b"%PDF-1.4\nlixo"), 422)
        expect(outsider.post(f"{base}/bf", headers=browser_headers(outsider), params={"arquivo": "bf.pdf"},
                             content=synthetic_bf_pdf()), 404)
        read = expect(author.post(f"{base}/bf", headers=mine, params={"arquivo": "bf.pdf"},
                                  content=synthetic_bf_pdf()), 200).json()
        assert read["has_bf"] and read["sources"]["bf"]["values"]["receita_orcamentaria"]["atual"] == 1000.0
        assert read["profile"]["gestor_nome"] == "Fulano de Tal" and read["profile"]["contador_crc"] == "012345/O-1"
        assert "documento" not in read["sources"]["bf"]["signatures"]["gestor"]
        assert read["warnings"] == [] and read["profile_added"] == []  # a ficha já veio do primeiro relatório
        shown = expect(author.get(fill), 200).json()
        texts = {field["id"]: field["text"] for field in shown["fields"]}
        assert texts == {"c1": "Município de Vila Teste - PE", "c2": "R$ 1.000,00.", "c3": "Saldo final R$ 260,00"}, texts
        assert shown["count"]["ok"] == 3 and shown["needs"] == []

        # Dados informados (FUNDEB) e ajuste por documento.
        data = expect(author.put(f"{base}/dados", headers=mine,
                                 json={"values": {"fundeb_fpm": 10.5, "fundeb_icms": 4.5, "fundeb_ipi": None}}),
                      200).json()
        assert data["sources"]["dados"] == {"fundeb_fpm": 10.5, "fundeb_icms": 4.5}
        assert any(field["key"] == "dado.fundeb_total" and field["text"] == "R$ 15,00"
                   for field in data["support"]["fields"])
        expect(author.put(f"{base}/dados", headers=mine, json={"values": {"outra": 1}}), 422)
        adjusted = expect(author.put(fill, headers=mine, json={"overrides": {"c1": "Câmara de {{info.municipio}}"}}),
                          200).json()
        assert adjusted["fields"][0]["text"] == "Câmara de Vila Teste" and adjusted["fields"][0]["override"]
        expect(outsider.get(fill), 404)

        # Word preenchido: sem grifo no que está pronto.
        response = expect(author.get(f"{fill}/docx"), 200)
        assert 'filename="NE-BF-vila-teste-2025.docx"' in response.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            document = archive.read("word/document.xml").decode()
        assert "Câmara de Vila Teste" in document and "R$ 1.000,00." in document and "highlight" not in document
        pdf = expect(author.get(f"{fill}/pdf"), 200)
        assert pdf.content.startswith(b"%PDF") and 'filename="NE-BF-vila-teste-2025.pdf"' in pdf.headers["content-disposition"]
        expect(outsider.get(f"{fill}/pdf"), 404)

        # Sem o PDF, os valores voltam a faltar e continuam grifados no Word.
        expect(author.delete(f"{base}/bf", headers=mine), 204)
        with zipfile.ZipFile(io.BytesIO(expect(author.get(f"{fill}/docx"), 200).content)) as archive:
            document = archive.read("word/document.xml").decode()
        assert "highlight" in document and "[COMPLETAR" in document
        batch = {"template": created["id"], "documents": [doc["id"]]}
        expect(author.post(f"{path}/lote", json=batch), 403)
        expect(outsider.post(f"{path}/lote", headers=browser_headers(outsider), json=batch), 404)
        response = expect(author.post(f"{path}/lote", headers=mine, json=batch), 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert sorted(archive.namelist()) == ["NE-BF-vila-teste-2025.docx", "PENDENCIAS.txt"], archive.namelist()
            assert "Vila Teste (2025)" in archive.read("PENDENCIAS.txt").decode()
        response = expect(author.post(f"{path}/lote", headers=mine, json={**batch, "format": "pdf"}), 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert sorted(archive.namelist()) == ["NE-BF-vila-teste-2025.pdf", "PENDENCIAS.txt"], archive.namelist()
            assert archive.read("NE-BF-vila-teste-2025.pdf").startswith(b"%PDF")
        expect(author.delete(item, headers=mine), 204)
        expect(author.get(fill), 404)
        expect(author.delete(base, headers=mine), 204)
    print("PASS: modelos do time (Word grifado), leitura do Balanço Financeiro em PDF, dados informados e Word preenchido.")


def verify_access_profiles(settings, group, password):
    """Perfil de diretor financeiro, padrões por perfil, ajustes por pessoa, chave geral e alertas (migração 0029)."""
    management = "/api/gestao"
    matrix = "/api/gestao/permissoes"
    director, plain = "fixture-director", "fixture-plain"
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as boss, httpx.Client(**settings) as accountant, \
            httpx.Client(**{**settings, "headers": {"Host": "monitor.example.invalid"}}) as tunnel:
        def login(client, name):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)

        def put(client, path, status=204, **payload):
            return expect(client.put(path, json=payload, headers=browser_headers(client)), status)

        def features(client):
            return expect(client.get("/api/minhas-carteiras"), 200).json()["features"]

        expect(admin.get(matrix), 401)
        expect(tunnel.get(matrix), 404)
        login(admin, "fixture-general")
        for name, role in ((director, "finance-director"), (plain, "accountant")):
            expect(admin.post(management, headers=browser_headers(admin), json={
                "operation": "create-account", "group_id": group, "username": name, "name": f"Conta {name}",
                "password": password, "role": role, "change_on_login": False}), 204)
        expect(admin.post(management, headers=browser_headers(admin), json={
            "operation": "create-account", "group_id": group, "username": "fixture-bad-role", "name": "Inválida",
            "password": password, "role": "gerente", "change_on_login": False}), 422)
        # O diretor sai do grupo do cadastro e vai para a Diretoria, que não é grupo de trabalho (migração 0036).
        groups = expect(admin.get(management), 200).json()
        directorate = next(item["id"] for item in groups if item["directorate"])
        users = {row["username"]: row for row in expect(admin.get(management, params={"group_id": group}), 200).json()["users"]}
        assert director not in users and "role" not in users[plain]
        board = {row["username"]: row for row in expect(admin.get(management, params={"group_id": directorate}), 200).json()["users"]}
        assert set(board) == {director} and board[director]["role"] == "finance-director"
        mapped = {item["id"]: item for item in expect(admin.get("/api/gestao/mapa"), 200).json()}
        assert mapped[directorate]["directorate"] and [m["username"] for m in mapped[directorate]["members"]] == [director]
        assert director not in [m["username"] for m in mapped[group]["members"]]
        assert directorate not in {item["id"] for item in expect(admin.get("/api/gestao/visao-geral"), 200).json()["groups"]}
        # Diretoria não recebe clientes nem contadores.
        expect(admin.post(management, headers=browser_headers(admin), json={
            "operation": "create-municipality", "group_id": directorate, "ibge": "2611606", "name": "Recife"}), 409)
        expect(admin.post(management, headers=browser_headers(admin), json={
            "operation": "create-account", "group_id": directorate, "username": "fixture-board-accountant",
            "name": "Contador na diretoria", "password": password, "role": "accountant", "change_on_login": False}), 409)
        login(boss, director)
        login(accountant, plain)

        profile = expect(boss.get("/api/minhas-carteiras"), 200).json()
        assert profile["profile"] == "diretor-financeiro" and "team_lead" not in profile
        assert {"consulta-pncp", *BID_NOTIFICATIONS, "prazos-licitacao", "solicitacoes"} <= set(profile["features"])
        # Catálogo de notificações: cada pessoa só vê os tipos liberados para ela, com a descrição de cada um.
        boss_catalog = {item["topic"]: item for item in expect(boss.get("/api/perfil/notificacoes"), 200).json()["catalog"]}
        plain_catalog = [item["topic"] for item in expect(accountant.get("/api/perfil/notificacoes"), 200).json()["catalog"]]
        assert {"publications", "changes", "deadlines", "contracts", "requests", "notices", "suggestions"} <= set(boss_catalog)
        assert "routines" not in boss_catalog and "test" not in boss_catalog
        assert boss_catalog["publications"]["source"].startswith("PNCP") and not boss_catalog["publications"]["mandatory"]
        assert plain_catalog == ["fiscal", "requests", "routines", "notices", "suggestions"], plain_catalog
        assert not {"analise-balancos", "notas-explicativas", "rotinas"} & set(profile["features"])
        assert expect(accountant.get("/api/minhas-carteiras"), 200).json()["profile"] == "contador"
        assert "consulta-pncp" not in features(accountant) and "analise-balancos" in features(accountant)
        expect(boss.get("/api/licitacoes", params=SEARCH), 200)
        expect(boss.get("/api/solicitacoes"), 200)
        expect(boss.get("/api/rotinas"), 403)
        tools = expect(boss.get("/api/ferramentas"), 200).json()
        assert tools["consulta-pncp"] and not tools["analise-balancos"] and not tools["indices-constitucionais"]
        expect(accountant.get("/api/licitacoes", params=SEARCH), 403)
        expect(accountant.get("/api/licitacoes/ficha/00000000000101/2026/1"), 403)
        expect(accountant.post("/api/licitacoes/atualizar", headers=browser_headers(accountant), json=SEARCH), 403)
        assert not expect(accountant.get("/api/ferramentas"), 200).json()["consulta-pncp"]
        expect(accountant.get("/api/rotinas"), 200)
        expect(accountant.get(matrix, headers=browser_headers(accountant)), 403)
        put(accountant, f"{matrix}/pessoas/{plain}/consulta-pncp", 403, enabled=True)

        data = expect(admin.get(matrix), 200).json()
        assert data["features"] == list(FEATURES)
        assert data["kinds"]["notif-contrato"] == "notificacao" and data["kinds"]["rotinas"] == "funcao"
        assert [item["topic"] for item in data["notifications"]] == [
            "publications", "changes", "deadlines", "contracts", "fiscal", "requests", "routines", "notices", "suggestions"]
        assert data["profiles"]["diretor-financeiro"]["notif-licitacao-nova"] and not data["profiles"]["contador"]["notif-contrato"]
        assert data["profiles"]["diretor-financeiro"]["consulta-pncp"] and not data["profiles"]["contador"]["consulta-pncp"]
        people = {row["username"]: row for row in data["people"]}
        assert people[director]["profile"] == "diretor-financeiro" and people[plain]["overrides"] == {}
        assert "fixture-general" not in people

        # Ajuste por pessoa: libera para um contador, bloqueia para o diretor e volta ao padrão.
        expect(admin.put(f"{matrix}/pessoas/{plain}/consulta-pncp", json={"enabled": True}), 403)
        expect(admin.put(f"{matrix}/pessoas/{plain}/consulta-pncp", headers=ORIGIN, json={"enabled": True}), 409)
        put(admin, f"{matrix}/pessoas/{plain}/consulta-pncp", enabled=True)
        expect(accountant.get("/api/licitacoes", params=SEARCH), 200)
        assert "consulta-pncp" in features(accountant) and "notif-licitacao-nova" not in features(accountant)
        put(admin, f"{matrix}/pessoas/{director}/consulta-pncp", enabled=False)
        expect(boss.get("/api/licitacoes", params=SEARCH), 403)
        put(admin, f"{matrix}/pessoas/{director}/consulta-pncp", enabled=None)
        expect(boss.get("/api/licitacoes", params=SEARCH), 200)
        people = {row["username"]: row for row in expect(admin.get(matrix), 200).json()["people"]}
        assert people[plain]["overrides"] == {"consulta-pncp": True} and people[director]["overrides"] == {}
        assert {row["username"]: row for row in expect(admin.get(management, params={"group_id": group}), 200).json()["users"]}[plain]["exceptions"] == 1
        put(admin, f"{matrix}/pessoas/{plain}/inexistente", 422, enabled=True)
        put(admin, f"{matrix}/pessoas/{plain}/rotinas", 422, enabled="sim")
        put(admin, f"{matrix}/pessoas/ninguem-aqui/rotinas", 404, enabled=True)
        put(admin, f"{matrix}/pessoas/fixture-general/rotinas", 404, enabled=True)

        # Padrão do perfil vale para todos do perfil; a chave geral da ferramenta vale acima de tudo.
        put(admin, f"{matrix}/perfis/contador/rotinas", enabled=False)
        expect(accountant.get("/api/rotinas"), 403)
        put(admin, f"{matrix}/perfis/contador/rotinas", enabled=True)
        expect(accountant.get("/api/rotinas"), 200)
        put(admin, f"{matrix}/perfis/gerente/rotinas", 422, enabled=True)
        put(admin, "/api/ferramentas/consulta-pncp", enabled=False)
        expect(boss.get("/api/licitacoes", params=SEARCH), 403)
        expect(admin.get("/api/licitacoes", params=SEARCH), 200)
        assert expect(admin.get(matrix), 200).json()["global"]["consulta-pncp"] is False
        put(admin, "/api/ferramentas/consulta-pncp", enabled=True)
        expect(boss.get("/api/licitacoes", params=SEARCH), 200)

        # Alertas de licitação só chegam a quem tem a função; avisos continuam para todos.
        with operator() as db:
            def alert(user, topic):
                return db.execute("SELECT naap_auth.raise_alert(%s, %s, %s, 'Teste', '', 'Cliente', NULL)",
                                  (user, topic, f"perfil:{topic}:{secrets.token_hex(4)}")).fetchone()[0]
            assert alert(director, "publications") and not alert(plain, "publications") and alert(plain, "notices")
            assert not alert(plain, "deadlines")

        # Troca de perfil pela Gestão: sair da diretoria exige o grupo de destino; voltar leva de novo à Diretoria.
        def set_role(current, role, status=204, **extra):
            expect(admin.post(management, headers=browser_headers(admin), json={
                "operation": "set-role", "group_id": current, "username": director, "role": role, **extra}), status)

        set_role(directorate, "team-lead", 409)
        set_role(directorate, "team-lead", 409, destination_group_id=directorate)
        set_role(directorate, "team-lead", destination_group_id=group)
        mine = expect(boss.get("/api/minhas-carteiras"), 200).json()
        assert mine["profile"] == "lider" and mine["group"] == "Grupo A de teste"
        set_role(group, "finance-director")
        mine = expect(boss.get("/api/minhas-carteiras"), 200).json()
        assert mine["profile"] == "diretor-financeiro" and mine["group"] == "Diretoria"
        set_role(directorate, "accountant", destination_group_id=group)
        assert expect(boss.get("/api/minhas-carteiras"), 200).json()["profile"] == "contador"
        expect(boss.get("/api/licitacoes", params=SEARCH), 403)
        set_role(group, "finance-director")
        with operator() as db:
            try:
                db.execute("UPDATE naap_auth.credential SET team_lead = true WHERE username = %s", (director,))
            except psycopg.errors.CheckViolation:
                pass
            else:
                raise AssertionError("Diretor financeiro aceitou liderança ao mesmo tempo.")
        with operator() as db:
            actions = dict(db.execute(
                "SELECT action, count(*) FROM naap_portfolio.audit_event WHERE action LIKE 'access.%%' "
                "OR action = 'profile.changed' GROUP BY action").fetchall())
            assert actions["access.account_granted"] >= 1 and actions["access.account_revoked"] >= 1
            assert actions["access.account_reset"] >= 1 and actions["profile.changed"] >= 2
            assert actions["access.profile_revoked"] >= 1 and actions["access.profile_granted"] >= 1
        spa(admin, "/gestao/permissoes")
    print("PASS: perfil de diretor financeiro, permissões por perfil e por pessoa, chave geral e alertas de licitação.")


def verify_org_chart(settings, group, password):
    """Organograma: diretoria no topo, grupos com líderes e equipe, cargo, presença e permissão (migração 0030)."""
    director, plain = "fixture-director", "fixture-plain"
    with operator() as db:
        board = db.execute("SELECT naap_auth.directorate_tenant()").fetchone()[0]
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as boss, httpx.Client(**settings) as accountant:
        def login(client, name):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)

        def find(chart, name):
            people = chart["directors"] + [p for g in chart["groups"] for p in g["leads"] + g["members"]]
            return next(person for person in people if person["username"] == name)

        expect(admin.get("/api/organograma"), 401)
        login(admin, "fixture-general")
        login(boss, director)
        login(accountant, plain)
        spa(boss, "/organograma")
        expect(accountant.get("/api/organograma"), 403)
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "set-job-title", "group_id": str(board), "username": director, "job_title": "x"}), 422)
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "set-job-title", "group_id": str(board), "username": director, "job_title": "y" * 81}), 422)
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "set-job-title", "group_id": str(board), "username": director, "job_title": "  Diretor financeiro  "}), 204)
        expect(accountant.post("/api/gestao", headers=browser_headers(accountant), json={
            "operation": "set-job-title", "group_id": group, "username": plain, "job_title": "Chefe"}), 403)
        users = {row["username"]: row for row in expect(admin.get("/api/gestao", params={"group_id": str(board)}), 200).json()["users"]}
        assert users[director]["job_title"] == "Diretor financeiro"

        # Presença: o login já conta como acesso (migração 0032, ausente até o primeiro sinal de uso);
        # ativo = online; aberto sem uso = ausente; logout = offline com a hora do último acesso.
        chart = expect(boss.get("/api/organograma"), 200).json()
        assert find(chart, plain)["presence"] == "ausente" and find(chart, plain)["last_seen_at"] is None
        assert [p["username"] for p in chart["directors"]] == [director]
        assert find(chart, director)["job_title"] == "Diretor financeiro"
        assert all("fixture-general" != p["username"] for g in chart["groups"] for p in g["leads"] + g["members"])
        expect(accountant.post("/api/presenca", json={"active": True}), 403)
        expect(accountant.post("/api/presenca", headers=browser_headers(accountant), json={"active": "sim"}), 422)
        expect(accountant.post("/api/presenca", headers=browser_headers(accountant), json={"active": True}), 204)
        assert find(expect(boss.get("/api/organograma"), 200).json(), plain)["presence"] == "online"
        with operator() as db:
            db.execute("UPDATE naap_auth.credential SET last_active_at = now() - interval '10 minutes', "
                       "last_seen_at = now() - interval '1 minute' WHERE username = %s", (plain,))
        expect(accountant.post("/api/presenca", headers=browser_headers(accountant), json={"active": False}), 204)
        assert find(expect(boss.get("/api/organograma"), 200).json(), plain)["presence"] == "ausente"
        expect(accountant.delete("/api/sessao", headers=ORIGIN), 204)
        with operator() as db:  # Sessões abertas em outros testes (outros "aparelhos") também terminam.
            db.execute("DELETE FROM naap_auth.session WHERE username = %s", (plain,))
        gone = find(expect(boss.get("/api/organograma"), 200).json(), plain)
        assert gone["presence"] == "offline" and gone["last_seen_at"]
        expect(admin.post("/api/presenca", headers=browser_headers(admin), json={"active": True}), 204)
        assert expect(admin.get("/api/organograma"), 200).json()["directors"]

        # A função "organograma" segue as regras de perfil e de ajuste por pessoa.
        login(accountant, plain)
        expect(admin.put(f"/api/gestao/permissoes/pessoas/{plain}/organograma", headers=browser_headers(admin),
                         json={"enabled": True}), 204)
        expect(accountant.get("/api/organograma"), 200)
        expect(admin.put(f"/api/gestao/permissoes/pessoas/{director}/organograma", headers=browser_headers(admin),
                         json={"enabled": False}), 204)
        expect(boss.get("/api/organograma"), 403)
        expect(admin.put(f"/api/gestao/permissoes/pessoas/{director}/organograma", headers=browser_headers(admin),
                         json={"enabled": None}), 204)
        expect(boss.get("/api/organograma"), 200)
    print("PASS: organograma (diretoria, grupos, cargo, presença online/ausente/offline e permissão).")


def verify_director_scope(settings, group_b, password):
    """Diretor financeiro sem carteira: alertas e panorama de todos os clientes da empresa (migração 0031)."""
    director, plain, owner = "fixture-director", "fixture-plain", "fixture-scope-b"
    now = datetime.now(UTC)

    def record(control, cnpj, ibge, **extra):
        return {"kind": "compra", "control": control, "cnpj": cnpj, "ibge": ibge, "title": f"Compra {control}",
                "status": "Divulgada no PNCP", "published": now.isoformat(), "updated": now.isoformat(),
                "deadline": (now + timedelta(days=3)).isoformat(), "summary": "Pregão eletrônico",
                "link": None, "snapshot": {"organization": "Fundo Municipal de Saúde", "modality": "Pregão eletrônico",
                                           "value": "15000.50"}, **extra}

    with operator() as db:
        # Cliente novo no grupo B (o diretor é do grupo A): município inteiro na carteira de um contador do B.
        as_operator(db, "account", hash_password(password), tenant=group_b, username=owner, name="Contador B2")
        grant_bids(db, owner)
        as_operator(db, "municipality", tenant=group_b, ibge="0000009", name="Prefeitura Diretoria")
        as_operator(db, "assign", username=owner, ibge="0000009", cnpj=None)
        assert "0000009" in db.execute("SELECT naap_auth.notifier_targets()").fetchone()[0]["cities"]
        db.execute("SELECT naap_auth.notifier_ingest(%s)", (Jsonb([
            record("00000000000909-1-000001/2026", "00000000000909", "0000009"),
            record("00000000000303-1-000001/2026", "00000000000303", "0000003"),  # município sem carteira
        ]),))
        alerts = dict(db.execute("SELECT username, title FROM naap_auth.alert WHERE dedupe_key = %s",
                                 ("pub:00000000000909-1-000001/2026",)).fetchall())
        assert set(alerts) >= {director, owner} and plain not in alerts, alerts
        assert alerts[director] == "Nova licitação · Fundo Municipal de Saúde · Prefeitura Diretoria"
        assert not db.execute("SELECT 1 FROM naap_auth.alert WHERE dedupe_key = %s AND username = %s",
                              ("pub:00000000000303-1-000001/2026", director)).fetchone()

    with httpx.Client(**settings) as boss, httpx.Client(**settings) as accountant, httpx.Client(**settings) as admin:
        expect(boss.get("/api/diretoria/panorama"), 401)
        for client, name in ((boss, director), (accountant, plain), (admin, "fixture-general")):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)
        spa(boss, "/diretoria/prazos")
        expect(accountant.get("/api/diretoria/panorama"), 403)
        expect(admin.get("/api/diretoria/panorama"), 403)
        expect(boss.get("/api/diretoria/panorama", params={"itens": 0}), 422)
        data = expect(boss.get("/api/diretoria/panorama"), 200).json()
        assert data["scope"]["groups"] >= 2 and data["scope"]["municipalities"] >= 2
        assert data["kpis"]["closing_7d"] >= 1 and data["kpis"]["published_7d"] >= 1
        item = next(row for row in data["closing"] if row["control"] == "00000000000909-1-000001/2026")
        assert item["groups"] == ["Grupo B de teste"] and item["city"] == "Prefeitura Diretoria"
        assert item["value"] == 15000.5 and item["organization"] == "Fundo Municipal de Saúde"
        listed = {row["control"] for key in ("closing", "recent", "contracts") for row in data[key]}
        assert "00000000000303-1-000001/2026" not in listed
        city = next(row for row in data["cities"] if row["code"] == "0000009")
        assert city["open"] == 1 and city["whole_city"] and city["groups"] == ["Grupo B de teste"]
        assert data["monitor"]["last_seen_at"]
        # A ficha mostra ao diretor os clientes da empresa ligados à licitação.
        ficha = expect(boss.get("/api/licitacoes/ficha/00000000000909/2026/1", timeout=30), 200).json()
        assert ficha["clients"] == ["Fundo Municipal de Saúde · Prefeitura Diretoria"]

        # Sem a função de alertas de licitação, o diretor deixa de receber (o contador segue recebendo).
        expect(admin.put(f"/api/gestao/permissoes/pessoas/{director}/notif-licitacao-nova", headers=browser_headers(admin),
                         json={"enabled": False}), 204)
        with operator() as db:
            db.execute("SELECT naap_auth.notifier_ingest(%s)",
                       (Jsonb([record("00000000000909-1-000002/2026", "00000000000909", "0000009")]),))
            got = {row[0] for row in db.execute("SELECT username FROM naap_auth.alert WHERE dedupe_key = %s",
                                                ("pub:00000000000909-1-000002/2026",)).fetchall()}
            assert owner in got and director not in got
        expect(admin.put(f"/api/gestao/permissoes/pessoas/{director}/notif-licitacao-nova", headers=browser_headers(admin),
                         json={"enabled": None}), 204)
        # Carteira própria do diretor (migração 0041): outra prefeitura fora das carteiras dos grupos.
        other = "fixture-director-2"
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "create-account", "group_id": str(group_b), "username": other, "name": "Outra Diretora",
            "password": password, "role": "finance-director", "change_on_login": False}), 204)
        spa(boss, "/carteira")
        mine = {"ibge": "2611606"}
        expect(boss.post("/api/minhas-carteiras/clientes", json=mine), 403)  # sem cabeçalhos do navegador
        expect(boss.post("/api/minhas-carteiras/clientes", headers=browser_headers(boss), json=mine), 204)
        expect(boss.post("/api/minhas-carteiras/clientes", headers=browser_headers(boss), json=mine), 409)
        cities = expect(boss.get("/api/minhas-carteiras"), 200).json()["municipalities"]
        assert [city["code"] for city in cities] == ["2611606"] and cities[0]["name"] == "Recife"
        with operator() as db:
            assert "2611606" in db.execute("SELECT naap_auth.notifier_targets()").fetchone()[0]["cities"]
            assert "2611606" in db.execute("SELECT naap_auth.fiscal_targets()").fetchone()[0]
            assert not db.execute("SELECT 1 FROM naap_auth.company_clients() WHERE municipality_code = '2611606'").fetchone()
            db.execute("SELECT naap_auth.notifier_ingest(%s)",
                       (Jsonb([record("00000000000611-1-000001/2026", "00000000000611", "2611606")]),))
            got = {row[0] for row in db.execute("SELECT username FROM naap_auth.alert WHERE dedupe_key = %s",
                                                ("pub:00000000000611-1-000001/2026",)).fetchall()}
            assert got == {director}, got  # nem a outra diretora nem os grupos recebem
        data = expect(boss.get("/api/diretoria/panorama"), 200).json()
        assert data["scope"]["own"] == 1 and data["scope"]["groups"] >= 2
        city = next(row for row in data["cities"] if row["code"] == "2611606")
        assert city["groups"] == ["Minha carteira"] and city["whole_city"] and city["open"] == 1
        with httpx.Client(**settings) as colleague:
            expect(colleague.post("/api/sessao", json={"username": other, "password": password}), 204)
            theirs = expect(colleague.get("/api/diretoria/panorama"), 200).json()
            assert theirs["scope"]["own"] == 0 and all(row["code"] != "2611606" for row in theirs["cities"])
            assert expect(colleague.get("/api/minhas-carteiras"), 200).json()["municipalities"] == []
        # A administração não cadastra clientes na Diretoria; a carteira é do próprio diretor.
        expect(admin.post("/api/gestao", headers=browser_headers(admin), json={
            "operation": "create-municipality", "group_id": next(item["id"] for item in expect(admin.get("/api/gestao"), 200).json()
                                                                if item["directorate"]), "ibge": "2611606", "name": "Recife"}), 409)
        expect(boss.post("/api/minhas-carteiras/clientes/remover", headers=browser_headers(boss), json={"ibge": "2611606"}), 204)
        assert expect(boss.get("/api/diretoria/panorama"), 200).json()["scope"]["own"] == 0
        # Atividade das equipes marca o diretor como diretor (antes aparecia como contador).
        acts = expect(admin.get("/api/gestao/atividade", params={"pessoa": director, "assunto": "carteira"}), 200).json()
        assert acts["items"] and {item["role"] for item in acts["items"]} == {"diretor"}
        # A lista de pessoas ignora a pessoa escolhida (serve para trocar de pessoa) e traz o papel certo.
        assert {p["username"]: p["role"] for p in acts["summary"]["people"]}[director] == "diretor"
    print("PASS: diretor financeiro (alertas e panorama de todos os grupos, carteira própria, ficha e permissão).")



def verify_client_panel(settings, password):
    """Painel do cliente da carteira (migração 0042): licitações gravadas pelo monitor e consulta ao vivo."""
    director, plain, owner = "fixture-director", "fixture-plain", "fixture-scope-b"
    path = "/api/carteira/cliente"
    with httpx.Client(**settings) as boss, httpx.Client(**settings) as accountant, \
            httpx.Client(**settings) as holder, httpx.Client(**settings) as admin:
        expect(boss.get(path, params={"ibge": "0000009"}), 401)
        for client, name in ((boss, director), (accountant, plain), (holder, owner), (admin, "fixture-general")):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)
        spa(holder, "/carteira/cliente/0000009")
        spa(holder, "/carteira/cliente/0000009/00000000000909")
        expect(holder.get(path, params={"ibge": "123"}), 422)
        expect(holder.get(path, params={"ibge": "0000009", "cnpj": "x"}), 422)
        expect(admin.get(path, params={"ibge": "0000009"}), 403)
        expect(accountant.get(path, params={"ibge": "0000009"}), 403)  # fora da carteira dele
        expect(holder.get(path, params={"ibge": "0000003"}), 403)  # fora da carteira
        expect(boss.get(path, params={"ibge": "0000003"}), 403)  # fora dos clientes da empresa
        # Sem Licitações liberada o painel abre (situação fiscal), mas sem licitações (migração 0044).
        with operator() as db:
            db.execute("DELETE FROM naap_auth.account_feature WHERE username = %s AND feature_key = 'consulta-pncp'", (owner,))
        bare = expect(holder.get(path, params={"ibge": "0000009"}), 200).json()
        assert bare["bids"] is False and bare["records"] == [] and bare["client"]["city"] == "Prefeitura Diretoria"
        expect(holder.get(f"{path}/pncp", params={"ibge": "0000009"}), 403)
        with operator() as db:
            db.execute("INSERT INTO naap_auth.account_feature (username, feature_key, enabled) VALUES (%s, 'consulta-pncp', true)",
                       (owner,))
        mine = expect(holder.get(path, params={"ibge": "0000009"}), 200).json()
        assert mine["bids"] is True
        assert mine["client"]["city"] == "Prefeitura Diretoria" and mine["client"]["whole"] and mine["monitored"]
        controls = {row["control"] for row in mine["records"]}
        assert "00000000000909-1-000001/2026" in controls and not any(c.startswith("00000000000303") for c in controls)
        row = next(row for row in mine["records"] if row["control"] == "00000000000909-1-000001/2026")
        assert row["kind"] == "compra" and row["deadline_at"] and row["value"] == 15000.5
        # Município inteiro na carteira cobre as entidades dele.
        entity = expect(holder.get(path, params={"ibge": "0000009", "cnpj": "00000000000909"}), 200).json()
        assert entity["client"]["cnpj"] == "00000000000909" and not entity["client"]["whole"]
        assert {row["cnpj"] for row in entity["records"]} == {"00000000000909"}
        # O diretor abre qualquer cliente da empresa.
        board = expect(boss.get(path, params={"ibge": "0000009"}), 200).json()
        assert {row["control"] for row in board["records"]} == controls
        # Consulta ao vivo: mesma regra de acesso; sem PNCP alcançável responde ok=false sem erro.
        expect(accountant.get(f"{path}/pncp", params={"ibge": "0000009"}), 403)
        live = expect(holder.get(f"{path}/pncp", params={"ibge": "0000009"}, timeout=60), 200).json()
        assert isinstance(live["records"], list) and (live["ok"] or live["message"])
        # Alertas por cliente (migração 0043): desligar a prefeitura silencia só ela, e as entidades dela.
        alerts = f"{path}/alertas"
        now = datetime.now(UTC)

        def publish(seq):
            control = f"00000000000909-1-00000{seq}/2026"
            with operator() as db:
                db.execute("SELECT naap_auth.notifier_ingest(%s)", (Jsonb([{
                    "kind": "compra", "control": control, "cnpj": "00000000000909", "ibge": "0000009",
                    "title": f"Compra {seq}", "status": "Divulgada no PNCP", "published": now.isoformat(),
                    "updated": now.isoformat(), "deadline": (now + timedelta(days=20)).isoformat(),
                    "summary": "Pregão", "link": None, "snapshot": {"organization": "Fundo Municipal de Saúde"}}]),))
                return {row[0] for row in db.execute("SELECT username FROM naap_auth.alert WHERE dedupe_key = %s",
                                                     (f"pub:{control}",)).fetchall()}

        expect(holder.put(alerts, params={"ibge": "0000009"}, json={"enabled": False}), 403)  # sem cabeçalhos do navegador
        expect(holder.put(alerts, params={"ibge": "0000003"}, headers=browser_headers(holder), json={"enabled": False}), 403)
        expect(holder.put(alerts, params={"ibge": "0000009"}, headers=browser_headers(holder), json={"enabled": "no"}), 422)
        expect(holder.put(alerts, params={"ibge": "0000009"}, headers=browser_headers(holder), json={"enabled": False}), 204)
        assert expect(holder.get(alerts), 200).json() == [{"ibge": "0000009", "cnpj": None}]
        assert expect(holder.get(path, params={"ibge": "0000009"}), 200).json()["muted"]
        assert expect(holder.get(path, params={"ibge": "0000009", "cnpj": "00000000000909"}), 200).json()["muted_by_city"]
        got = publish(3)
        assert owner not in got and director in got, got
        expect(holder.put(alerts, params={"ibge": "0000009"}, headers=browser_headers(holder), json={"enabled": True}), 204)
        assert owner in publish(4)
        # Só a entidade.
        expect(holder.put(alerts, params={"ibge": "0000009", "cnpj": "00000000000909"}, headers=browser_headers(holder),
                          json={"enabled": False}), 204)
        assert owner not in publish(5)
        expect(holder.put(alerts, params={"ibge": "0000009", "cnpj": "00000000000909"}, headers=browser_headers(holder),
                          json={"enabled": True}), 204)
        assert expect(holder.get(alerts), 200).json() == []
    print("PASS: painel do cliente (licitações gravadas, consulta ao vivo, alertas por cliente, diretor e permissões).")


CAUC_ITEMS = ("1.1", "1.2", "1.3", "3.3", "4.2")


def cauc_csv(searched, rows):
    """CSV no formato do Tesouro (ISO-8859-1, ';', datas dd/mm/aa, '!' = sem comprovação, legenda no fim)."""
    lines = [f'"Data da Pesquisa: {searched:%d/%m/%Y}"', '"Tipo de Ente: Municípios"',
             '"Abrangência: CNPJ principal dos Entes Federados"',
             ";".join(f'"{name}"' for name in ("UF", "Nome do Ente Federado", "Código IBGE", "Código SIAFI", "Região",
                                               "População", "Fonte", *CAUC_ITEMS))]
    for code, name, values in rows:
        cells = [f'"{value:%d/%m/%y}"' if isinstance(value, datetime) else f'"{value}"' for value in values]
        lines.append(f'"PE";"{name}";"{code}";"2305";"NE";"22680";;' + ";".join(cells))
    lines += ['"Código do Itens";"Exigência"', '"I";"Obrigações de Adimplência Financeira"',
              '"1.1";"Regularidade quanto a Tributos, a Contribuições Previdenciárias Federais e à Dívida Ativa da União"',
              '"1.4";"Item fora das colunas"', '"IV";"Adimplemento de Obrigações Constitucionais ou Legais"',
              '"4.2";"Regularidade Previdenciária"']
    return parse_cauc("\r\n".join(lines).encode("latin-1"))


def verify_fiscal_monitor(settings, group, password):
    """Situação fiscal (migração 0035): CAUC diário, alertas de pendência, tela por carteira e Siconfi."""
    owner, outsider, director, city = "fixture-fiscal", "fixture-fiscal-off", "fixture-director", "0000071"
    day1, day2, day3 = (datetime(2026, 12, day) for day in (10, 11, 12))
    far = datetime(2027, 6, 30)

    def ingest(parsed):
        with operator() as db:
            db.execute("SELECT naap_auth.fiscal_cauc_legend(%s)", (Jsonb(parsed["legend"]),))
            return db.execute("SELECT naap_auth.fiscal_cauc_ingest(%s, %s)",
                              (parsed["searched"], Jsonb(parsed["rows"]))).fetchone()[0]

    def alerts(key):
        with operator() as db:
            return dict(db.execute("SELECT username, title FROM naap_auth.alert WHERE dedupe_key = %s", (key,)).fetchall())

    parsed = cauc_csv(day1, [(city, "Água Fiscal", (far, day1, "!", far, far)),
                             ("0000072", "Sem Carteira", ("!", "!", "!", "!", "!"))])
    assert parsed["searched"].isoformat() == "2026-12-10" and len(parsed["rows"]) == 2
    assert parsed["rows"][0]["items"] == {"1.1": "2027-06-30", "1.2": "2026-12-10", "1.3": "!", "3.3": "2027-06-30",
                                          "4.2": "2027-06-30"}
    assert parsed["rows"][0]["name"] == "Água Fiscal" and parsed["rows"][0]["population"] == "22680"
    assert [entry["code"] for entry in parsed["legend"]] == ["1.1", "4.2"]
    with operator() as db:
        as_operator(db, "account", hash_password(password), tenant=group, username=owner, name="Contadora Fiscal")
        as_operator(db, "account", hash_password(password), tenant=group, username=outsider, name="Sem município")
        as_operator(db, "municipality", tenant=group, ibge=city, name="Prefeitura Fiscal")
        as_operator(db, "entity", tenant=group, ibge=city, cnpj="00000000000771", name="Câmara Fiscal")
        as_operator(db, "assign", username=owner, ibge=city, cnpj="00000000000771")  # entidade do município basta
        assert city in db.execute("SELECT naap_auth.fiscal_targets()").fetchone()[0]
    assert ingest(parsed) == 0  # Primeira carga só registra.
    # Dia 2: 1.1 perde a comprovação, 1.3 regulariza, 3.3 passa a vencer em 10 dias.
    raised = ingest(cauc_csv(day2, [(city, "Água Fiscal", ("!", day2, far, datetime(2026, 12, 21), far)),
                                    ("0000072", "Sem Carteira", (far, far, far, far, far))]))
    got = alerts(f"cauc:{city}:2026-12-11")
    assert raised >= 2 and set(got) >= {owner, director} and outsider not in got, got
    assert got[owner] == "CAUC · Água Fiscal-PE: 1 nova pendência, 1 regularizada, 1 vence em até 15 dias", got[owner]
    assert not alerts("cauc:0000072:2026-12-11")  # Município sem carteira: guarda a situação, sem alerta.
    assert ingest(cauc_csv(day2, [(city, "Água Fiscal", ("!", "!", "!", "!", "!"))])) == 0  # Mesmo dia: ignora.
    with operator() as db:
        db.execute("SELECT naap_auth.fiscal_siconfi_store(%s, 2026, %s)", (city, Jsonb(compact_deliveries([{
            "instituicao": "Prefeitura Municipal de Água Fiscal - PE", "entregavel": "Relatório de Gestão Fiscal",
            "periodo": 2, "periodicidade": "Q", "status_relatorio": "HO", "data_status": "2026-09-24T16:25:30Z",
            "forma_envio": "M"}])),))
        db.execute("SELECT naap_auth.fiscal_source_report('cauc', true, 'marcador', '2026-12-11', NULL)")

    with httpx.Client(**settings) as accountant, httpx.Client(**settings) as other, httpx.Client(**settings) as boss, \
            httpx.Client(**settings) as admin:
        expect(accountant.get("/api/situacao-fiscal"), 401)
        for client, name in ((accountant, owner), (other, outsider), (boss, director), (admin, "fixture-general")):
            expect(client.post("/api/sessao", json={"username": name, "password": password}), 204)
        spa(accountant, "/situacao-fiscal")
        data = expect(accountant.get("/api/situacao-fiscal"), 200).json()
        assert data["scope"] == "carteira" and [row["code"] for row in data["municipalities"]] == [city]
        row = data["municipalities"][0]
        assert row["name"] == "Água Fiscal" and row["uf"] == "PE" and row["searched_on"] == "2026-12-11"
        assert row["items"]["1.1"] == {"value": "!", "state": "pendente"}
        assert row["items"]["1.2"]["state"] == "regular" and row["items"]["3.3"]["state"] == "vencendo"
        assert row["counts"] == {"pendente": 1, "vencendo": 1, "regular": 3}
        assert {(change["item"], change["kind"]) for change in row["changes"]} == {("1.1", "pendente"), ("1.3", "regularizado")}
        assert row["siconfi"][0]["year"] == 2026 and row["siconfi"][0]["deliveries"][0]["status"] == "HO"
        assert data["sources"]["cauc"]["searched_on"] == "2026-12-11" and "marker" not in data["sources"]["cauc"]
        labels = {item["code"]: item for item in data["items"]}
        assert labels["4.2"]["section"] == "Adimplemento de Obrigações Constitucionais ou Legais"
        assert expect(other.get("/api/situacao-fiscal"), 200).json()["municipalities"] == []
        company = expect(boss.get("/api/situacao-fiscal"), 200).json()
        assert company["scope"] == "empresa" and city in {row["code"] for row in company["municipalities"]}
        assert "0000072" not in {row["code"] for row in company["municipalities"]}
        assert city in {row["code"] for row in expect(admin.get("/api/situacao-fiscal"), 200).json()["municipalities"]}
        settings_data = expect(accountant.get(PREFERENCES), 200).json()
        assert settings_data["preferences"]["fiscal"] is True and "fiscal" in {i["topic"] for i in settings_data["catalog"]}

        # Função desligada para a pessoa: some a tela; notificação desligada: some o alerta (o diretor segue).
        base = "/api/gestao/permissoes/pessoas"
        expect(admin.put(f"{base}/{owner}/situacao-fiscal", headers=browser_headers(admin), json={"enabled": False}), 204)
        expect(accountant.get("/api/situacao-fiscal"), 403)
        expect(admin.put(f"{base}/{owner}/situacao-fiscal", headers=browser_headers(admin), json={"enabled": None}), 204)
        expect(accountant.get("/api/situacao-fiscal"), 200)
        expect(admin.put(f"{base}/{owner}/notif-situacao-fiscal", headers=browser_headers(admin), json={"enabled": False}), 204)
        assert "fiscal" not in {i["topic"] for i in expect(accountant.get(PREFERENCES), 200).json()["catalog"]}
        ingest(cauc_csv(day3, [(city, "Água Fiscal", ("!", "!", far, datetime(2026, 12, 21), far))]))
        got = alerts(f"cauc:{city}:2026-12-12")
        assert director in got and owner not in got, got
        expect(admin.put(f"{base}/{owner}/notif-situacao-fiscal", headers=browser_headers(admin), json={"enabled": None}), 204)
        # Preferência da pessoa: desligar "Situação fiscal" no perfil também silencia.
        prefs = {**DEFAULT_PREFERENCES, "fiscal": False}
        expect(accountant.put(PREFERENCES, headers=browser_headers(accountant), json={"preferences": prefs}), 200)
        ingest(cauc_csv(datetime(2026, 12, 14), [(city, "Água Fiscal", ("!", "!", "!", datetime(2026, 12, 21), far))]))
        assert owner not in alerts(f"cauc:{city}:2026-12-14")
    print("PASS: situação fiscal (CAUC diário com alertas, carteira, diretor, Siconfi, permissões e preferência).")


def verify_admin_console(settings, password):
    """Central técnica (migração 0038): registro de entradas, rotinas, logs e senha provisória de administrador."""
    owner = "fixture-general"
    newcomer = "fixture-admin-provisional"
    temporary = secrets.token_urlsafe(18)
    chosen = secrets.token_urlsafe(18)
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as fresh, httpx.Client(**settings) as accountant:
        expect(admin.post("/api/sessao", json={"username": owner, "password": password}), 204)
        expect(accountant.post("/api/sessao", json={"username": "fixture-colleague-b", "password": "senha errada"}), 401)
        # Quem digita a senha no campo de usuário não deixa a senha no log: usuário inexistente fica sem nome.
        expect(accountant.post("/api/sessao", json={"username": "Senha-Digitada-Errado", "password": "x"}), 401)
        expect(accountant.post("/api/sessao", json={"username": "fixture-a", "password": password}), 204)
        for path in ("/api/gestao/sistema", "/api/gestao/sistema/logs"):
            expect(accountant.get(path), 403)
        expect(fresh.get("/api/gestao/sistema"), 401)

        with operator() as db:
            assert db.execute("SELECT count(*) FROM naap_auth.login_event WHERE username IS NULL AND area = 'desconhecida' "
                              "AND outcome = 'senha_incorreta'").fetchone()[0] >= 1
            assert db.execute("SELECT count(*) FROM naap_auth.login_event WHERE username ILIKE 'senha-digitada%'").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM naap_auth.login_event WHERE username = %s AND area = 'gestao' "
                              "AND outcome = 'sucesso'", (owner,)).fetchone()[0] >= 1
        console = expect(admin.get("/api/gestao/sistema"), 200).json()
        assert console["database"]["migration"]["version"] >= 38
        assert console["logins"]["last_24h"]["sucesso"] >= 2 and console["logins"]["last_24h"]["senha_incorreta"] >= 1
        assert len(console["logins"]["days"]) == 14 and len(console["logins"]["days"][0]["day"]) == 10
        assert set(console["jobs"]["internal"]) == {"pncp-coleta", "notificacoes-envio", "backup-agendado"}
        assert {"runtime", "backups", "notifications", "ai", "balance_queue", "sessions"} <= set(console)
        assert "password_hash" not in str(console) and "scrypt" not in str(console)

        # Rotinas internas gravam a última execução com o papel do notificador (sem acesso à Gestão).
        from backend.mvp import notifier
        with notifier.connect() as db:
            db.execute("SELECT naap_auth.job_report('pncp-coleta', true, 1500, NULL, %s)", (Jsonb({"targets": 3, "alerts": 1}),))
            db.execute("SELECT naap_auth.job_report('notificacoes-envio', false, 20, 'SMTP recusou', '{}')")
        with notifier.connect() as db:
            try:
                db.execute("SELECT naap_auth.general_admin_console(%s)", ("0" * 64,))
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("O notificador leu o painel da Gestão.")
        jobs = expect(admin.get("/api/gestao/sistema"), 200).json()["jobs"]["internal"]
        assert jobs["pncp-coleta"]["runs_ok"] == 1 and jobs["pncp-coleta"]["detail"] == {"targets": 3, "alerts": 1}
        assert jobs["pncp-coleta"]["last_duration_ms"] == 1500 and jobs["pncp-coleta"]["last_ok_at"]
        assert jobs["notificacoes-envio"]["runs_failed"] == 1 and jobs["notificacoes-envio"]["last_error"] == "SMTP recusou"

        logs = "/api/gestao/sistema/logs"
        page = expect(admin.get(logs, params={"tipo": "acessos", "limite": 2}), 200).json()
        assert len(page["items"]) == 2 and page["more"] is True
        older = expect(admin.get(logs, params={"tipo": "acessos", "limite": 200, "antes": page["items"][-1]["at"]}), 200).json()
        assert all(item["at"] < page["items"][-1]["at"] for item in older["items"]) and older["items"]
        expect(admin.get(logs, params={"tipo": "qualquer"}), 422)
        expect(admin.get(logs, params={"limite": 500}), 422)
        assert isinstance(expect(admin.get(logs, params={"tipo": "envios"}), 200).json()["items"], list)
        # Filtros e resumo (migração 0040): resultado, área, busca literal e período; resumo só na primeira página.
        full = expect(admin.get(logs, params={"tipo": "acessos", "limite": 200}), 200).json()
        counts = full["summary"]["by_result"]
        assert full["summary"]["total"] == sum(counts.values()) and counts.get("senha_incorreta")
        assert len(full["items"]) == min(full["summary"]["total"], 200)
        failed = expect(admin.get(logs, params={"tipo": "acessos", "resultado": "senha_incorreta", "limite": 200}), 200).json()
        assert failed["items"] and {item["outcome"] for item in failed["items"]} == {"senha_incorreta"}
        assert len(failed["items"]) == min(counts["senha_incorreta"], 200) and failed["summary"]["by_result"] == counts
        mine = expect(admin.get(logs, params={"tipo": "acessos", "busca": owner.upper(), "area": "gestao", "periodo": "24h"}), 200).json()
        assert mine["items"] and {item["username"] for item in mine["items"]} == {owner}
        assert expect(admin.get(logs, params={"tipo": "acessos", "busca": "%"}), 200).json()["items"] == []
        assert older["summary"] is None
        expect(admin.get(logs, params={"tipo": "acessos", "resultado": "sent"}), 422)
        expect(admin.get(logs, params={"tipo": "acessos", "periodo": "1ano"}), 422)
        expect(admin.get(logs, params={"busca": "x" * 101}), 422)
        actions = expect(admin.get(logs, params={"tipo": "administracao", "resultado": "success", "busca": "administrador"}), 200).json()
        assert all(item["outcome"] == "success" for item in actions["items"])

        # Novo administrador com senha provisória: entra, mas a Gestão fica bloqueada no banco até trocar a senha.
        administrators = "/api/gestao/administradores"
        expect(admin.post(administrators, headers=browser_headers(admin), json={
            "operation": "create-administrator", "username": newcomer, "name": "Admin provisório", "password": temporary}), 204)
        listed = {row["username"]: row for row in expect(admin.get(administrators, headers=browser_headers(admin)), 200).json()}
        assert listed[newcomer]["change_on_login"] is True and listed[owner]["last_login_at"]
        expect(fresh.post("/api/sessao", json={"username": newcomer, "password": temporary}), 204)
        profile = expect(fresh.get("/api/minhas-carteiras"), 200).json()
        assert profile["general_admin"] and profile["must_change_password"] is True
        for path in ("/api/gestao/visao-geral", "/api/gestao/sistema", "/api/gestao", "/api/gestao/backups"):
            expect(fresh.get(path, headers=browser_headers(fresh)), 403)
        expect(fresh.post("/api/avisos", headers=browser_headers(fresh), json={
            "kind": "novidade", "title": "Não pode", "severity": "info"}), 403)
        expect(fresh.post("/api/perfil/senha", headers=browser_headers(fresh),
                          json={"current_password": temporary, "new_password": chosen}), 204)
        assert "must_change_password" not in expect(fresh.get("/api/minhas-carteiras"), 200).json()
        expect(fresh.get("/api/gestao/sistema"), 200)

        # Redefinição do acesso de outro administrador: senha nova provisória derruba as sessões dele.
        reset = {"operation": "set-administrator-password", "username": newcomer}
        expect(admin.post(administrators, headers=browser_headers(admin), json={**reset, "password": "curta"}), 422)
        expect(admin.post(administrators, headers=browser_headers(admin), json={**reset, "username": owner, "password": temporary}), 409)
        expect(fresh.post(administrators, headers=browser_headers(fresh), json={**reset, "username": owner, "password": temporary}), 204)
        expect(admin.get("/api/sessao"), 401)
        expect(admin.post("/api/sessao", json={"username": owner, "password": temporary}), 204)
        assert expect(admin.get("/api/minhas-carteiras"), 200).json()["must_change_password"] is True
        expect(admin.get("/api/gestao/sistema"), 403)
        expect(admin.post("/api/perfil/senha", headers=browser_headers(admin),
                          json={"current_password": temporary, "new_password": password}), 204)
        expect(admin.get("/api/gestao/sistema"), 200)
        # Só exigir a troca (sem senha nova) mantém a senha e as sessões.
        expect(admin.post(administrators, headers=browser_headers(admin), json={**reset, "change_on_login": True}), 204)
        assert expect(fresh.get("/api/minhas-carteiras"), 200).json()["must_change_password"] is True
        expect(admin.post(administrators, headers=browser_headers(admin), json={**reset, "change_on_login": False}), 204)
        expect(fresh.get("/api/gestao/sistema"), 200)
        audit = expect(admin.get(logs, params={"tipo": "administracao"}), 200).json()["items"]
        assert any(item["action"] == "general_admin.password_set" for item in audit)
        expect(admin.post(administrators, headers=browser_headers(admin), json={"operation": "revoke-administrator", "username": newcomer}), 204)
    print("PASS: central técnica, registro de entradas e rotinas, logs paginados e senha provisória de administrador.")


def verify_group_edit(settings, stored, password):
    """Editar grupo, transferir carteira e mover pessoa de grupo (migração 0046), sem misturar dados de perfis."""
    path = "/api/gestao"
    with httpx.Client(**settings) as admin, httpx.Client(**settings) as leaver, httpx.Client(**settings) as heir:
        expect(admin.post("/api/sessao", json={"username": "fixture-general", "password": password}), 204)
        headers = browser_headers(admin)

        def change(operation, status=204, **fields):
            return expect(admin.post(path, headers=headers, json={"operation": operation, **fields}), status)

        def group_named(name):
            return next((item["id"] for item in expect(admin.get(path), 200).json() if item["name"] == name), None)

        change("create-group", name="Grupo de origem")
        change("create-group", name="Grupo de destino")
        change("create-group", 409, name="grupo de DESTINO ")
        origin, target = group_named("Grupo de origem"), group_named("Grupo de destino")
        with operator() as db:
            for username, name in (("fixture-move-leaver", "Quem muda"), ("fixture-move-heir", "Quem assume"),
                                   ("fixture-move-third", "Terceira pessoa")):
                as_operator(db, "account", stored, tenant=origin, username=username, name=name)
            as_operator(db, "account", stored, tenant=target, username="fixture-move-local", name="Já no destino")
            as_operator(db, "municipality", tenant=origin, ibge="0000004", name="Prefeitura de origem")
            as_operator(db, "entity", tenant=origin, ibge="0000004", cnpj="00000000000104", name="Entidade de origem")
            directorate = str(db.execute("SELECT tenant_id FROM naap_portfolio.tenant WHERE directorate").fetchone()[0])
        change("assign", group_id=origin, username="fixture-move-leaver", ibge="0000004", cnpj=None)
        change("assign", group_id=origin, username="fixture-move-leaver", ibge="0000004", cnpj="00000000000104")
        with operator() as db:
            leaver_account = db.execute("SELECT account_id FROM naap_auth.credential WHERE username = 'fixture-move-leaver'"
                                        ).fetchone()[0]
            db.execute("INSERT INTO naap_auth.portfolio_note (tenant_id, account_id, municipality_code, cnpj, content) "
                       "VALUES (%s, %s, '0000004', '00000000000104', 'Anotação pessoal')", (origin, leaver_account))
            db.execute("INSERT INTO naap_auth.balance_analysis (tenant_id, account_id, municipality_code, cnpj, "
                       "client_name, fiscal_year) VALUES (%s, %s, '0000004', '00000000000104', 'Entidade de origem', 2025)",
                       (origin, leaver_account))
        expect(leaver.post("/api/sessao", json={"username": "fixture-move-leaver", "password": password}), 204)
        expect(heir.post("/api/sessao", json={"username": "fixture-move-heir", "password": password}), 204)

        # Cor fixa por grupo (migração 0049): grupos novos recebem cores diferentes; só a administração troca.
        colors = {item["id"]: item["color"] for item in expect(admin.get("/api/gestao/mapa", headers=headers), 200).json()
                  if not item["directorate"]}
        assert colors[origin] and colors[target] and colors[origin] != colors[target], colors
        assert all(1 <= value <= 8 for value in colors.values()), colors
        change("set-group-color", group_id=target, color=colors[origin])
        change("set-group-color", 422, group_id=target, color=9)
        change("set-group-color", 409, group_id=directorate, color=2)
        expect(leaver.post(path, headers=browser_headers(leaver),
                           json={"operation": "set-group-color", "group_id": origin, "color": 3}), 403)
        recolored = {item["id"]: item["color"] for item in expect(admin.get("/api/gestao/mapa", headers=headers), 200).json()}
        assert recolored[target] == colors[origin], recolored
        chart = {item["id"]: item["color"] for item in expect(admin.get("/api/organograma"), 200).json()["groups"]}
        assert chart.get(origin) == colors[origin], chart
        change("set-group-color", group_id=target, color=colors[target])

        # Renomear: nome único, só grupos de trabalho, só a administração.
        change("rename-group", group_id=origin, name="  Grupo   de origem renomeado ")
        assert group_named("Grupo de origem renomeado") == origin
        change("rename-group", 409, group_id=origin, name="GRUPO DE DESTINO")
        change("rename-group", 409, group_id=directorate, name="Outra diretoria")
        change("rename-group", 422, group_id=origin, name="   ")
        expect(heir.post(path, headers=browser_headers(heir),
                         json={"operation": "rename-group", "group_id": origin, "name": "Invadido"}), 403)

        # Transferir carteira: só para alguém ativo do mesmo grupo; quem assume não vê os dados de quem entregou.
        cities = expect(admin.get(path, params={"group_id": origin}), 200).json()
        mine = [row for row in cities["assignments"] if row["username"] == "fixture-move-leaver"]
        assert len(mine) == 2, cities["assignments"]
        whole = next(row["id"] for row in mine if row.get("cnpj") is None)
        move = {"group_id": origin, "username": "fixture-move-leaver"}
        change("transfer-portfolio", 409, **move, to_username="fixture-move-local")
        change("transfer-portfolio", 409, **move, to_username="fixture-move-leaver")
        expect(admin.post(path, headers=ORIGIN, json={"operation": "transfer-portfolio", **move,
                                                      "to_username": "fixture-move-heir"}), 409)
        change("transfer-portfolio", **move, to_username="fixture-move-heir", assignment_ids=[whole])
        held = expect(heir.get("/api/minhas-carteiras"), 200).json()["municipalities"]
        assert [city["name"] for city in held] == ["Prefeitura de origem"] and held[0]["municipal_scope"], held
        assert expect(heir.get("/api/balancos"), 200).json()["analyses"] == []
        assert len(expect(leaver.get("/api/balancos"), 200).json()["analyses"]) == 1
        change("transfer-portfolio", **move, to_username="fixture-move-heir")
        change("transfer-portfolio", 409, **move, to_username="fixture-move-heir")
        assert expect(leaver.get("/api/minhas-carteiras"), 200).json()["municipalities"] == []

        # Mudar de grupo: a pessoa leva os próprios dados; a carteira fica no grupo de origem.
        change("move-member", 409, **move, destination_group_id=origin)
        change("move-member", 409, **move, destination_group_id=directorate)
        change("move-member", **move, destination_group_id=target)
        with operator() as db:
            assert str(db.execute("SELECT tenant_id FROM naap_auth.credential WHERE username = 'fixture-move-leaver'"
                                  ).fetchone()[0]) == target
            assert str(db.execute("SELECT tenant_id FROM naap_auth.balance_analysis WHERE account_id = %s",
                                  (leaver_account,)).fetchone()[0]) == target
            assert db.execute("SELECT count(*) FROM naap_auth.portfolio_note WHERE account_id = %s AND tenant_id = %s",
                              (leaver_account, target)).fetchone() == (1,)
            copies = db.execute("SELECT archived_at IS NOT NULL FROM naap_portfolio.municipality WHERE tenant_id = %s "
                                "UNION ALL SELECT archived_at IS NOT NULL AND NOT monitoring_enabled "
                                "FROM naap_portfolio.organization WHERE tenant_id = %s", (target, target)).fetchall()
            assert copies == [(True,), (True,)], copies
            assert db.execute("SELECT archived_at FROM naap_portfolio.municipality WHERE tenant_id = %s",
                              (origin,)).fetchone() == (None,)
        assert len(expect(leaver.get("/api/balancos"), 200).json()["analyses"]) == 1
        mapped = {group["id"]: group for group in expect(admin.get(path + "/mapa"), 200).json()}
        assert "fixture-move-leaver" not in [m["username"] for m in mapped[origin]["members"]]
        assert "fixture-move-leaver" in [m["username"] for m in mapped[target]["members"]]
        assert mapped[target]["municipalities"] == 0 and not mapped[origin]["deletable"]

        # Mudar com sucessor: a carteira passa para quem fica e a pessoa chega como líder no destino.
        change("move-member", 409, group_id=origin, username="fixture-move-heir", destination_group_id=target,
               successor="fixture-move-local")
        change("move-member", group_id=origin, username="fixture-move-heir", destination_group_id=target,
               successor="fixture-move-third", lead=True)
        mapped = {group["id"]: group for group in expect(admin.get(path + "/mapa"), 200).json()}
        third = next(m for m in mapped[origin]["members"] if m["username"] == "fixture-move-third")
        assert len(third["clients"]) == 2, third
        heir_row = next(m for m in mapped[target]["members"] if m["username"] == "fixture-move-heir")
        assert heir_row["lead"] and heir_row["clients"] == []
        assert expect(heir.get("/api/minhas-carteiras"), 200).json()["team_lead"]

        # Excluir grupo: só vazio e com o nome digitado.
        change("delete-group", 409, group_id=origin, confirm_name="Grupo de origem renomeado")
        change("create-group", name="Grupo vazio")
        empty = group_named("Grupo vazio")
        assert {group["id"]: group for group in expect(admin.get(path + "/mapa"), 200).json()}[empty]["deletable"]
        change("delete-group", 422, group_id=empty, confirm_name="Outro nome")
        change("delete-group", 409, group_id=directorate, confirm_name="Diretoria")
        change("delete-group", group_id=empty, confirm_name="grupo vazio")
        assert group_named("Grupo vazio") is None
        with operator() as db:
            actions = [row[0] for row in db.execute(
                "SELECT action FROM naap_portfolio.audit_event WHERE action IN ('group.renamed', 'portfolio.transferred', "
                "'account.moved', 'account.moved_out', 'group.deleted') ORDER BY occurred_at").fetchall()]
        assert actions.count("portfolio.transferred") == 3 and actions.count("account.moved_out") == 2, actions
        assert "group.renamed" in actions and "group.deleted" in actions
    print("PASS: editar e excluir grupo, transferir carteira e mover pessoa de grupo sem misturar dados de perfis.")


def main():
    assert normalize_origin("https://Portal.example.invalid:443") == "https://portal.example.invalid"
    for origin in ("http://example.invalid", "https://example.invalid:99999", "https://example.invalid/path"):
        try:
            normalize_origin(origin)
        except ValueError:
            continue
        raise AssertionError("Origem inválida aceita")
    password = secrets.token_urlsafe(27)
    stored = hash_password(password)
    users = ("fixture-a", "fixture-colleague", "fixture-b")
    with operator() as db:
        a = as_operator(db, "group", name="Grupo A de teste")
        b = as_operator(db, "group", name="Grupo B de teste")
        as_operator(db, "account", stored, tenant=a, username=users[0], name="Contador A")
        as_operator(db, "account", stored, tenant=a, username=users[1], name="Colega sem atribuição")
        as_operator(db, "account", stored, tenant=b, username=users[2], name="Contador B")
        as_operator(db, "municipality", tenant=a, ibge="0000001", name="Prefeitura A")
        as_operator(db, "municipality", tenant=a, ibge="0000003", name="Prefeitura não atribuída")
        as_operator(db, "municipality", tenant=b, ibge="0000002", name="Prefeitura B")
        as_operator(db, "entity", tenant=a, ibge="0000001", cnpj="00000000000101", name="Entidade A")
        as_operator(db, "entity", tenant=a, ibge="0000001", cnpj="00000000000102", name="Entidade A reservada")
        as_operator(db, "entity", tenant=b, ibge="0000002", cnpj="00000000000103", name="Entidade B")
        as_operator(db, "assign", username=users[0], ibge="0000001", cnpj="00000000000101")
        as_operator(db, "assign", username=users[2], ibge="0000002", cnpj=None)
        # Licitações e seus alertas saem do padrão do contador (migração 0029): as contas de teste recebem ajuste próprio.
        grant_bids(db, *users)

    settings = {"base_url": "http://mvp:8010", "headers": {"Host": "127.0.0.1:8010"}, "timeout": 10}
    with httpx.Client(**settings) as client_a, httpx.Client(**settings) as colleague, httpx.Client(**settings) as client_b:
        expect(client_a.get("/api/saude"), 200)
        # A SPA é pública e só contém código; todos os dados ficam atrás das rotas /api.
        for page in ("/", "/carteira", "/gestao/pessoas", "/ferramentas/limites-dispensa"):
            spa(client_a, page)
        assert expect(client_a.get("/perfil/licitacoes"), 308).headers["location"] == "/licitacoes"
        for page in ("/static/index.html", "/docs", "/openapi.json", "/static/ausente.js", "/administracao", "/qualquer"):
            expect(client_a.get(page), 404)
        for api in ("/api/avisos", "/api/solicitacoes", "/api/pessoas", "/api/ferramentas", "/api/gestao/visao-geral"):
            expect(client_a.get(api), 401)
        expect(client_a.get("/api/sessao"), 401)
        expect(client_a.get(PREFERENCES), 401)
        expect(client_a.put(PREFERENCES, headers=ORIGIN, json={"preferences": DEFAULT_PREFERENCES}), 401)
        expect(client_a.get("/api/licitacoes", params=SEARCH), 401)
        expect(client_a.get("/api/licitacoes/ficha/00000000000101/2026/1"), 401)
        expect(client_a.post("/api/licitacoes/atualizar", headers=ORIGIN, json=SEARCH), 401)
        expect(client_a.get("/api/minhas-carteiras"), 401)
        expect(client_a.get(NOTE_A), 401)
        expect(client_a.post("/api/sessao", json={"username": users[0], "password": "incorreta"}), 401)
        for _ in range(5):
            expect(client_a.post("/api/sessao", json={"username": "fixture-unknown", "password": "incorreta"}), 401)
        expect(client_a.post("/api/sessao", json={"username": "fixture-unknown", "password": "incorreta"}), 429)
        invalid = "f" * 129
        response = expect(client_a.post("/api/sessao", json={"username": users[0], "password": invalid}), 422)
        assert invalid not in response.text, "A resposta de validação repetiu a senha."
        expect(client_a.post("/api/sessao", headers={"Origin": "https://example.invalid"},
                             json={"username": users[0], "password": password}), 403)
        auth = expect(client_a.post("/api/sessao", json={"username": users[0], "password": password}), 204)
        cookie = auth.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=28800" in cookie
        assert expect(client_a.get("/minhas-carteiras"), 308).headers["location"] == "/carteira"
        expect(client_a.get("/api/gestao/visao-geral"), 403)
        expect(client_a.get("/api/perfil/equipe/relatorio"), 403)
        expect(client_a.put("/api/ferramentas/validador-cnpj", headers={**ORIGIN, **browser_headers(client_a)}, json={"enabled": False}), 403)
        first_session = expect(client_a.get("/api/sessao"), 200).json()
        assert expect(client_a.get("/api/licitacoes", params=SEARCH), 200).json() == {"result": None}
        expect(client_a.post("/api/licitacoes/atualizar", json=SEARCH), 403)
        expect(client_a.post("/api/licitacoes/atualizar", headers={"Origin": "https://example.invalid"}, json=SEARCH), 403)
        portfolio_a = expect(client_a.get("/api/minhas-carteiras", params={"tenant": b, "account": users[2]}), 200)
        data_a = portfolio_a.json()
        assert data_a["group"] == "Grupo A de teste"
        assert [row["name"] for row in data_a["municipalities"]] == ["Prefeitura A"]
        assert [row["name"] for row in data_a["municipalities"][0]["entities"]] == ["Entidade A"]
        assert not data_a["municipalities"][0]["municipal_scope"]

        expect(colleague.post("/api/sessao", json={"username": users[1], "password": password}), 204)
        assert expect(colleague.get("/api/minhas-carteiras"), 200).json()["municipalities"] == []
        expect(client_b.post("/api/sessao", json={"username": users[2], "password": password}), 204)
        data_b = expect(client_b.get("/api/minhas-carteiras"), 200).json()
        assert data_b["group"] == "Grupo B de teste"
        assert [row["name"] for row in data_b["municipalities"]] == ["Prefeitura B"]
        assert [row["name"] for row in data_b["municipalities"][0]["entities"]] == ["Entidade B"]
        assert data_b["municipalities"][0]["municipal_scope"]
        with operator() as db:
            as_operator(db, "assign", username=users[1], ibge="0000001", cnpj=None)
        verify_portfolio_notes(client_a, colleague, client_b)
        selected = verify_preferences(client_a, colleague)
        verify_bid_review(client_a, colleague, client_b)
        assert preferences_of(client_b) == DEFAULT_PREFERENCES
        assert not any(item["title"].startswith("Nova licitação")
                       for item in expect(client_b.get("/api/alertas"), 200).json()["items"])
        print("PASS: sessão, senha inválida, origem externa e isolamento de tenant, contador e entidade.")

        with operator() as db:
            as_operator(db, "revoke", username=users[0], ibge="0000001", cnpj="00000000000101")
            db.execute("UPDATE naap_auth.session SET expires_at = now() - interval '1 second' WHERE username = %s",
                       (users[2],))
        assert expect(client_a.get("/api/minhas-carteiras"), 200).json()["municipalities"] == []
        revoked_headers = browser_headers(client_a)
        # Cliente fora da carteira: a anotação continua da dona, só para leitura (migração 0047).
        assert expect(client_a.get(NOTE_A, headers=revoked_headers), 200).json() == \
            {"content": "", "revision": 2, "editable": False}
        expect(client_a.get(NOTE_A.replace("00000000000101", "00000000000102"), headers=revoked_headers), 404)
        expect(client_a.put(NOTE_A, headers=revoked_headers, json={"content": "Revogada", "revision": 2}), 404)
        expect(client_b.get("/api/minhas-carteiras"), 401)
        expect(client_b.get("/api/licitacoes", params=SEARCH), 401)
        expect(client_b.get(PREFERENCES), 401)
        saved = client_a.cookies.get("naap_session")
        expect(client_a.delete("/api/sessao"), 204)
        expect(client_a.get("/api/minhas-carteiras", headers={"Cookie": f"naap_session={saved}"}), 401)
        expect(client_a.get("/api/licitacoes", params=SEARCH), 401)
        expect(client_a.get(PREFERENCES), 401)
        expect(client_a.post("/api/sessao", json={"username": users[0], "password": password}), 204)
        assert expect(client_a.get("/api/sessao"), 200).json() != first_session
        assert preferences_of(client_a) == selected
        with operator() as db:
            as_operator(db, "disable", username=users[1])
        expect(colleague.get("/api/minhas-carteiras"), 401)
        expect(colleague.get(PREFERENCES), 401)
        print("PASS: revogação de carteira, expiração, logout com revogação do token e conta desativada.")

        print("PASS: perfil protegido, consulta PNCP autenticada e preferências persistentes e isoladas.")

    verify_demo_admin(settings, b, stored, password)
    verify_general_admin(settings, b, stored, password)
    verify_tunnel(settings, users[0], password)
    verify_staff_roles(settings, a, b, password)
    verify_password_change(settings, a, password)
    verify_password_reset(settings, a, stored, password)
    verify_suggestions(settings, a, stored, password)
    verify_routines(settings, a, stored, password)
    verify_backup(settings, password)
    verify_clients(settings, stored, password)
    verify_balance_notes(settings, a, stored, password)
    verify_team_templates(settings, a, stored, password)
    verify_access_profiles(settings, a, password)
    verify_org_chart(settings, a, password)
    verify_director_scope(settings, b, password)
    verify_client_panel(settings, password)
    verify_fiscal_monitor(settings, a, password)
    verify_admin_console(settings, password)
    verify_group_edit(settings, stored, password)


if __name__ == "__main__":
    main()
