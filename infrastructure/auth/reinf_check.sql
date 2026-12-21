-- Migração 0048: conciliação EFD-Reinf (R-4010) x relatório de empenhos pagos.
-- O contador abre uma conferência por cliente da carteira e competência (mês), envia o relatório de empenhos pagos
-- (PDF do sistema contábil) e os eventos R-4010 (XML ou planilha). A API lê os arquivos e grava só os lançamentos
-- lidos (os arquivos não ficam guardados); o resultado é recalculado a cada leitura, sem IA. Cada conferência é
-- particular de quem a criou. Função 'conciliacao-reinf' na matriz de permissões (contador e líder por padrão).

CREATE TABLE naap_auth.reinf_check (
    check_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    account_id uuid NOT NULL,
    municipality_code text NOT NULL,
    cnpj text CHECK (cnpj ~ '^[A-Z0-9]{12}[0-9]{2}$'),
    client_name text NOT NULL CHECK (char_length(client_name) BETWEEN 1 AND 300),
    period date NOT NULL CHECK (extract(day FROM period) = 1 AND period >= DATE '2018-01-01'),
    elements text[] NOT NULL DEFAULT '{36}'
        CHECK (cardinality(elements) <= 99 AND array_to_string(elements, ',') ~ '^([0-9]{2}(,[0-9]{2})*)?$'),
    ledger jsonb,
    ledger_file text CHECK (char_length(ledger_file) <= 200),
    ledger_at timestamptz,
    events jsonb,
    events_file text CHECK (char_length(events_file) <= 200),
    events_at timestamptz,
    justifications jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(justifications) = 'object'),
    summary jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (tenant_id, account_id) REFERENCES naap_portfolio.account (tenant_id, account_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, municipality_code)
        REFERENCES naap_portfolio.municipality (tenant_id, ibge_code) ON DELETE CASCADE,
    UNIQUE NULLS NOT DISTINCT (tenant_id, account_id, municipality_code, cnpj, period)
);
CREATE INDEX reinf_check_owner ON naap_auth.reinf_check (tenant_id, account_id, period DESC);

INSERT INTO naap_auth.tool_setting (tool_key) VALUES ('conciliacao-reinf') ON CONFLICT DO NOTHING;
INSERT INTO naap_auth.feature (feature_key, position, kind) VALUES ('conciliacao-reinf', 45, 'funcao');
INSERT INTO naap_auth.profile_feature (profile, feature_key, enabled) VALUES
    ('contador', 'conciliacao-reinf', true), ('lider', 'conciliacao-reinf', true),
    ('diretor-financeiro', 'conciliacao-reinf', false);

CREATE FUNCTION naap_auth.reinf_actor(session_digest text)
    RETURNS naap_auth.credential LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.require_member(session_digest);
BEGIN
    IF NOT naap_auth.feature_allowed(actor.username, 'conciliacao-reinf') THEN
        RAISE EXCEPTION 'Tool disabled' USING ERRCODE = '55P03';
    END IF;
    RETURN actor;
END;
$function$;

CREATE FUNCTION naap_auth.reinf_owned(actor naap_auth.credential, target uuid)
    RETURNS naap_auth.reinf_check LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    item naap_auth.reinf_check;
BEGIN
    SELECT * INTO item FROM naap_auth.reinf_check
    WHERE check_id = target AND tenant_id = actor.tenant_id AND account_id = actor.account_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Check not found' USING ERRCODE = 'P0002';
    END IF;
    RETURN item;
END;
$function$;

CREATE FUNCTION naap_auth.reinf_audit(actor naap_auth.credential, item naap_auth.reinf_check, act text)
    RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
    INSERT INTO naap_portfolio.audit_event (tenant_id, actor_account_id, action, resource_type, resource_key, outcome)
    VALUES (actor.tenant_id, actor.account_id, act, 'municipality',
            item.municipality_code || CASE WHEN item.cnpj IS NULL THEN '' ELSE ':' || item.cnpj END, 'success');
$function$;

CREATE FUNCTION naap_auth.reinf_json(item naap_auth.reinf_check, full_detail boolean)
    RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $function$
    SELECT jsonb_build_object(
        'id', item.check_id, 'municipality', item.municipality_code, 'cnpj', item.cnpj, 'client', item.client_name,
        'period', item.period, 'elements', to_jsonb(item.elements), 'ledger_file', item.ledger_file,
        'ledger_at', item.ledger_at, 'events_file', item.events_file, 'events_at', item.events_at,
        'summary', item.summary, 'created_at', item.created_at, 'updated_at', item.updated_at)
    || CASE WHEN full_detail THEN jsonb_build_object(
        'ledger', item.ledger, 'events', item.events, 'justifications', item.justifications) ELSE '{}'::jsonb END;
$function$;

CREATE FUNCTION naap_auth.reinf_list(session_digest text)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.reinf_actor(session_digest);
BEGIN
    RETURN coalesce((SELECT jsonb_agg(naap_auth.reinf_json(r, false) ORDER BY r.period DESC, r.updated_at DESC)
                     FROM naap_auth.reinf_check AS r
                     WHERE r.tenant_id = actor.tenant_id AND r.account_id = actor.account_id), '[]'::jsonb);
END;
$function$;

CREATE FUNCTION naap_auth.reinf_get(session_digest text, target uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.reinf_actor(session_digest);
    item naap_auth.reinf_check;
BEGIN
    SELECT * INTO item FROM naap_auth.reinf_check
    WHERE check_id = target AND tenant_id = actor.tenant_id AND account_id = actor.account_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Check not found' USING ERRCODE = 'P0002';
    END IF;
    RETURN naap_auth.reinf_json(item, true);
END;
$function$;

-- Abre (ou devolve) a conferência do cliente na competência. Os elementos marcados vêm da última conferência
-- do mesmo cliente, para a escolha ficar salva por entidade.
CREATE FUNCTION naap_auth.reinf_open(session_digest text, p_municipality text, p_cnpj text, p_period date)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.reinf_actor(session_digest);
    name text;
    item naap_auth.reinf_check;
BEGIN
    SELECT * INTO item FROM naap_auth.reinf_check
    WHERE tenant_id = actor.tenant_id AND account_id = actor.account_id AND municipality_code = p_municipality
      AND cnpj IS NOT DISTINCT FROM p_cnpj AND period = p_period;
    IF FOUND THEN
        RETURN naap_auth.reinf_json(item, false) || jsonb_build_object('created', false);
    END IF;
    PERFORM 1 FROM naap_portfolio.assignment AS a
    WHERE a.tenant_id = actor.tenant_id AND a.account_id = actor.account_id
      AND a.municipality_code = p_municipality AND a.revoked_at IS NULL
      AND (a.cnpj IS NULL OR a.cnpj = p_cnpj);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Portfolio item outside scope' USING ERRCODE = 'P0002';
    END IF;
    IF p_cnpj IS NULL THEN
        SELECT m.name INTO name FROM naap_portfolio.municipality AS m
        WHERE m.tenant_id = actor.tenant_id AND m.ibge_code = p_municipality;
    ELSE
        SELECT o.name || ' · ' || m.name INTO name
        FROM naap_portfolio.organization AS o
        JOIN naap_portfolio.municipality AS m ON m.tenant_id = o.tenant_id AND m.ibge_code = o.municipality_code
        WHERE o.tenant_id = actor.tenant_id AND o.municipality_code = p_municipality AND o.cnpj = p_cnpj;
    END IF;
    IF name IS NULL THEN
        RAISE EXCEPTION 'Portfolio item outside scope' USING ERRCODE = 'P0002';
    END IF;
    IF (SELECT count(*) FROM naap_auth.reinf_check
        WHERE tenant_id = actor.tenant_id AND account_id = actor.account_id) >= 500 THEN
        RAISE EXCEPTION 'Too many checks' USING ERRCODE = '54000';
    END IF;
    INSERT INTO naap_auth.reinf_check (tenant_id, account_id, municipality_code, cnpj, client_name, period, elements)
    VALUES (actor.tenant_id, actor.account_id, p_municipality, p_cnpj, left(name, 300), p_period,
            coalesce((SELECT r.elements FROM naap_auth.reinf_check AS r
                      WHERE r.tenant_id = actor.tenant_id AND r.account_id = actor.account_id
                        AND r.municipality_code = p_municipality AND r.cnpj IS NOT DISTINCT FROM p_cnpj
                      ORDER BY r.period DESC LIMIT 1), '{36}'))
    RETURNING * INTO item;
    PERFORM naap_auth.reinf_audit(actor, item, 'reinf.opened');
    RETURN naap_auth.reinf_json(item, false) || jsonb_build_object('created', true);
END;
$function$;

-- Grava o que a API leu de um arquivo ('contabil' ou 'reinf') e o resumo recalculado.
CREATE FUNCTION naap_auth.reinf_source(session_digest text, target uuid, p_side text, p_data jsonb, p_file text,
                                       p_summary jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.reinf_actor(session_digest);
    item naap_auth.reinf_check := naap_auth.reinf_owned(actor, target);
BEGIN
    IF p_side NOT IN ('contabil', 'reinf') OR jsonb_typeof(p_data) <> 'object' THEN
        RAISE EXCEPTION 'Invalid source' USING ERRCODE = '23514';
    END IF;
    IF p_side = 'contabil' THEN
        UPDATE naap_auth.reinf_check SET ledger = p_data, ledger_file = left(p_file, 200), ledger_at = clock_timestamp(),
            summary = p_summary, updated_at = clock_timestamp()
        WHERE check_id = item.check_id RETURNING * INTO item;
    ELSE
        UPDATE naap_auth.reinf_check SET events = p_data, events_file = left(p_file, 200), events_at = clock_timestamp(),
            summary = p_summary, updated_at = clock_timestamp()
        WHERE check_id = item.check_id RETURNING * INTO item;
    END IF;
    PERFORM naap_auth.reinf_audit(actor, item, CASE p_side WHEN 'contabil' THEN 'reinf.ledger_read' ELSE 'reinf.events_read' END);
    RETURN naap_auth.reinf_json(item, true);
END;
$function$;

CREATE FUNCTION naap_auth.reinf_settings(session_digest text, target uuid, p_elements text[], p_justifications jsonb,
                                         p_summary jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.reinf_actor(session_digest);
    item naap_auth.reinf_check := naap_auth.reinf_owned(actor, target);
BEGIN
    UPDATE naap_auth.reinf_check
    SET elements = coalesce(p_elements, elements), justifications = coalesce(p_justifications, justifications),
        summary = p_summary, updated_at = clock_timestamp()
    WHERE check_id = item.check_id RETURNING * INTO item;
    RETURN naap_auth.reinf_json(item, true);
END;
$function$;

CREATE FUNCTION naap_auth.reinf_delete(session_digest text, target uuid)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.reinf_actor(session_digest);
    item naap_auth.reinf_check := naap_auth.reinf_owned(actor, target);
BEGIN
    DELETE FROM naap_auth.reinf_check WHERE check_id = item.check_id;
    PERFORM naap_auth.reinf_audit(actor, item, 'reinf.deleted');
END;
$function$;

-- Quem muda de grupo leva as próprias conferências (mesma regra das análises e notas, migração 0047).
CREATE OR REPLACE FUNCTION naap_auth.carry_personal_data(subject naap_auth.credential, destination uuid)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    source uuid := subject.tenant_id;
    new_cities text[];
    new_entities text[];
BEGIN
    INSERT INTO naap_portfolio.account (tenant_id, account_id, display_name)
    SELECT destination, a.account_id, a.display_name FROM naap_portfolio.account AS a
    WHERE a.tenant_id = source AND a.account_id = subject.account_id
    ON CONFLICT (tenant_id, account_id) DO UPDATE SET display_name = EXCLUDED.display_name;
    WITH used AS (
        SELECT municipality_code FROM naap_auth.balance_analysis WHERE tenant_id = source AND account_id = subject.account_id
        UNION SELECT municipality_code FROM naap_auth.note_document
              WHERE tenant_id = source AND account_id = subject.account_id AND municipality_code IS NOT NULL
        UNION SELECT municipality_code FROM naap_auth.portfolio_note WHERE tenant_id = source AND account_id = subject.account_id
        UNION SELECT municipality_code FROM naap_auth.reinf_check WHERE tenant_id = source AND account_id = subject.account_id
    ), added AS (
        INSERT INTO naap_portfolio.municipality (tenant_id, ibge_code, name)
        SELECT destination, m.ibge_code, m.name FROM naap_portfolio.municipality AS m JOIN used ON used.municipality_code = m.ibge_code
        WHERE m.tenant_id = source
          AND NOT EXISTS (SELECT 1 FROM naap_portfolio.municipality AS d WHERE d.tenant_id = destination AND d.ibge_code = m.ibge_code)
        RETURNING ibge_code
    )
    SELECT coalesce(array_agg(ibge_code), '{}') INTO new_cities FROM added;

    WITH used AS (
        SELECT cnpj FROM naap_auth.balance_analysis WHERE tenant_id = source AND account_id = subject.account_id AND cnpj IS NOT NULL
        UNION SELECT cnpj FROM naap_auth.note_document
              WHERE tenant_id = source AND account_id = subject.account_id AND cnpj IS NOT NULL AND municipality_code IS NOT NULL
        UNION SELECT cnpj FROM naap_auth.portfolio_note WHERE tenant_id = source AND account_id = subject.account_id AND cnpj IS NOT NULL
        UNION SELECT cnpj FROM naap_auth.reinf_check WHERE tenant_id = source AND account_id = subject.account_id AND cnpj IS NOT NULL
    ), added AS (
        INSERT INTO naap_portfolio.organization (tenant_id, cnpj, municipality_code, name, monitoring_enabled)
        SELECT destination, o.cnpj, o.municipality_code, o.name, false
        FROM naap_portfolio.organization AS o JOIN used ON used.cnpj = o.cnpj
        WHERE o.tenant_id = source
          AND NOT EXISTS (SELECT 1 FROM naap_portfolio.organization AS d WHERE d.tenant_id = destination AND d.cnpj = o.cnpj)
        RETURNING cnpj
    )
    SELECT coalesce(array_agg(cnpj), '{}') INTO new_entities FROM added;

    UPDATE naap_portfolio.organization SET archived_at = clock_timestamp()
    WHERE tenant_id = destination AND cnpj = ANY (new_entities);
    UPDATE naap_portfolio.municipality SET archived_at = clock_timestamp()
    WHERE tenant_id = destination AND ibge_code = ANY (new_cities);

    UPDATE naap_auth.balance_analysis SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    UPDATE naap_auth.note_document SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    UPDATE naap_auth.reinf_check SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    UPDATE naap_auth.portfolio_note SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    UPDATE naap_auth.suggestion SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    UPDATE naap_auth.routine_run SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    UPDATE naap_auth.routine_question SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    -- Rotinas pessoais (checklists, POPs e perguntas guardadas pela pessoa) vão junto; as do grupo ficam.
    UPDATE naap_auth.routine SET tenant_id = destination
    WHERE scope = 'pessoal' AND tenant_id = source AND account_id = subject.account_id;
    -- O sino perde os avisos do grupo antigo; avisos do sistema (para todos) e os demais alertas ficam.
    DELETE FROM naap_auth.alert AS al
    WHERE al.username = subject.username AND al.topic = 'notices'
      AND al.dedupe_key IN (SELECT 'aviso:' || n.notice_id FROM naap_auth.notice AS n WHERE n.tenant_id = source);
    UPDATE naap_auth.ai_usage SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
    DELETE FROM naap_auth.ai_quota AS q WHERE q.tenant_id = destination AND q.account_id = subject.account_id
        AND EXISTS (SELECT 1 FROM naap_auth.ai_quota AS s WHERE s.tenant_id = source AND s.account_id = subject.account_id);
    UPDATE naap_auth.ai_quota SET tenant_id = destination WHERE tenant_id = source AND account_id = subject.account_id;
END;
$function$;

DO $grants$
DECLARE
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'reinf_actor(text)', 'reinf_owned(naap_auth.credential, uuid)',
        'reinf_audit(naap_auth.credential, naap_auth.reinf_check, text)', 'reinf_json(naap_auth.reinf_check, boolean)']
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION naap_auth.%s FROM PUBLIC', signature);
    END LOOP;
    FOREACH signature IN ARRAY ARRAY[
        'reinf_list(text)', 'reinf_get(text, uuid)', 'reinf_open(text, text, text, date)',
        'reinf_source(text, uuid, text, jsonb, text, jsonb)', 'reinf_settings(text, uuid, text[], jsonb, jsonb)',
        'reinf_delete(text, uuid)']
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION naap_auth.%s FROM PUBLIC', signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION naap_auth.%s TO naap_portfolio_api', signature);
    END LOOP;
END;
$grants$;
