-- Migração 0049: cor fixa de cada grupo de trabalho, igual em todas as telas e em todos os temas.
-- Antes a cor saía da posição do grupo na tela e de variáveis do tema; no tema da administração quase todas
-- viravam o mesmo verde. Agora cada grupo guarda uma das 8 cores da paleta (tenant.color), escolhida ao criar
-- (a menos usada entre os grupos de trabalho) e que a administração pode trocar em Editar grupo.

ALTER TABLE naap_portfolio.tenant ADD COLUMN color smallint CHECK (color BETWEEN 1 AND 8);

-- Grupo de trabalho: não é a Diretoria nem o grupo da administração, de demonstração ou de admin temporário.
CREATE FUNCTION naap_auth.work_group(target_tenant uuid)
    RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $function$
    SELECT EXISTS (SELECT 1 FROM naap_portfolio.tenant WHERE tenant_id = target_tenant AND NOT directorate)
       AND NOT EXISTS (SELECT 1 FROM naap_auth.credential
                       WHERE tenant_id = target_tenant AND (general_admin OR temporary_admin_until IS NOT NULL))
       AND NOT EXISTS (SELECT 1 FROM naap_auth.demo_group WHERE tenant_id = target_tenant);
$function$;

-- A cor menos usada entre os grupos de trabalho (empate: a de menor número).
CREATE FUNCTION naap_auth.next_group_color(except_tenant uuid)
    RETURNS smallint LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $function$
    SELECT slot::smallint FROM generate_series(1, 8) AS slot
    ORDER BY (SELECT count(*) FROM naap_portfolio.tenant AS t
              WHERE t.color = slot AND t.tenant_id IS DISTINCT FROM except_tenant AND naap_auth.work_group(t.tenant_id)),
             slot
    LIMIT 1;
$function$;

CREATE FUNCTION naap_auth.assign_group_color()
    RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
BEGIN
    IF NEW.color IS NULL AND NOT NEW.directorate THEN
        NEW.color := naap_auth.next_group_color(NEW.tenant_id);
    END IF;
    RETURN NEW;
END;
$function$;
CREATE TRIGGER tenant_group_color BEFORE INSERT ON naap_portfolio.tenant
    FOR EACH ROW EXECUTE FUNCTION naap_auth.assign_group_color();

-- Grupos que já existem: cores 1, 2, 3... em ordem alfabética (Grupo A, B, C, D ficam todos diferentes).
UPDATE naap_portfolio.tenant AS t SET color = ranked.slot
FROM (
    SELECT tenant_id, ((row_number() OVER (ORDER BY lower(name), tenant_id) - 1) % 8 + 1)::smallint AS slot
    FROM naap_portfolio.tenant WHERE naap_auth.work_group(tenant_id)
) AS ranked
WHERE ranked.tenant_id = t.tenant_id;

CREATE FUNCTION naap_auth.general_admin_set_group_color(session_digest text, target_tenant uuid, new_color integer)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.require_general_admin(session_digest);
    item naap_portfolio.tenant := naap_auth.require_work_group(actor, target_tenant);
BEGIN
    IF new_color IS NULL OR new_color NOT BETWEEN 1 AND 8 THEN
        RAISE EXCEPTION 'Invalid group color' USING ERRCODE = '22023';
    END IF;
    IF item.color IS NOT DISTINCT FROM new_color THEN
        RETURN;
    END IF;
    UPDATE naap_portfolio.tenant SET color = new_color WHERE tenant_id = item.tenant_id;
    INSERT INTO naap_portfolio.audit_event (tenant_id, actor_service, action, resource_type, resource_key, outcome)
    VALUES (item.tenant_id, 'general-admin:' || actor.account_id, 'group.recolored', 'tenant', item.tenant_id::text, 'success');
END;
$function$;

-- Mapa de grupos e organograma passam a devolver a cor de cada grupo.
CREATE OR REPLACE FUNCTION naap_auth.general_admin_group_map(session_digest text)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $function$
DECLARE
    actor naap_auth.credential := naap_auth.require_general_admin(session_digest);
BEGIN
    RETURN coalesce((
        SELECT jsonb_agg(jsonb_build_object(
            'id', t.tenant_id,
            'name', t.name,
            'directorate', t.directorate,
            'color', t.color,
            'municipalities', (SELECT count(*) FROM naap_portfolio.municipality AS m
                               WHERE m.tenant_id = t.tenant_id AND m.archived_at IS NULL),
            'entities', (SELECT count(*) FROM naap_portfolio.organization AS o
                         WHERE o.tenant_id = t.tenant_id AND o.archived_at IS NULL),
            'disabled', (SELECT count(*) FROM naap_auth.credential AS c
                         WHERE c.tenant_id = t.tenant_id AND NOT c.enabled AND NOT c.general_admin
                           AND c.temporary_admin_until IS NULL),
            'deletable', NOT t.directorate
                AND NOT EXISTS (SELECT 1 FROM naap_auth.credential WHERE tenant_id = t.tenant_id)
                AND NOT EXISTS (SELECT 1 FROM naap_portfolio.municipality WHERE tenant_id = t.tenant_id)
                AND NOT EXISTS (SELECT 1 FROM naap_auth.note_document WHERE tenant_id = t.tenant_id)
                AND NOT EXISTS (SELECT 1 FROM naap_auth.suggestion WHERE tenant_id = t.tenant_id)
                AND NOT EXISTS (SELECT 1 FROM naap_auth.routine_run WHERE tenant_id = t.tenant_id)
                AND NOT EXISTS (SELECT 1 FROM naap_auth.routine_question WHERE tenant_id = t.tenant_id)
                AND NOT EXISTS (SELECT 1 FROM naap_auth.ai_usage WHERE tenant_id = t.tenant_id),
            'members', coalesce((
                SELECT jsonb_agg(jsonb_build_object(
                    'username', c.username, 'name', a.display_name, 'lead', c.team_lead,
                    'director', c.staff_profile = 'diretor-financeiro',
                    'clients', coalesce((
                        SELECT jsonb_agg(jsonb_build_object('city', m.name, 'entity', o.name)
                                         ORDER BY m.name, o.name NULLS FIRST, g.assignment_id)
                        FROM naap_portfolio.assignment AS g
                        JOIN naap_portfolio.municipality AS m
                          ON (m.tenant_id, m.ibge_code) = (g.tenant_id, g.municipality_code)
                        LEFT JOIN naap_portfolio.organization AS o ON (o.tenant_id, o.cnpj) = (g.tenant_id, g.cnpj)
                        WHERE (g.tenant_id, g.account_id) = (c.tenant_id, c.account_id) AND g.revoked_at IS NULL
                    ), '[]'::jsonb)
                ) ORDER BY c.team_lead DESC, a.display_name, c.username)
                FROM naap_auth.credential AS c JOIN naap_portfolio.account AS a USING (tenant_id, account_id)
                WHERE c.tenant_id = t.tenant_id AND c.enabled
                  AND NOT c.general_admin AND c.temporary_admin_until IS NULL
            ), '[]'::jsonb)
        ) ORDER BY t.directorate DESC, t.name, t.tenant_id)
        FROM naap_portfolio.tenant AS t
        WHERE naap_auth.operational_group(t.tenant_id, actor.tenant_id)
    ), '[]'::jsonb);
END;
$function$;

CREATE OR REPLACE FUNCTION naap_auth.org_chart_data()
    RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $function$
    WITH people AS (
        SELECT c.*, a.display_name, t.name AS group_name, naap_auth.access_profile_of(c) AS profile,
               naap_auth.presence_of(c) AS presence,
               (SELECT count(*) FROM naap_portfolio.assignment AS g
                WHERE (g.tenant_id, g.account_id) = (c.tenant_id, c.account_id) AND g.revoked_at IS NULL) AS clients
        FROM naap_auth.credential AS c
        JOIN naap_portfolio.account AS a USING (tenant_id, account_id)
        JOIN naap_portfolio.tenant AS t ON t.tenant_id = c.tenant_id
        WHERE c.enabled AND NOT c.general_admin AND c.temporary_admin_until IS NULL
    ), cards AS (
        SELECT p.*, jsonb_build_object('username', p.username, 'name', p.display_name, 'job_title', p.job_title,
                   'profile', p.profile, 'group', p.group_name, 'clients', p.clients, 'presence', p.presence,
                   'last_seen_at', CASE WHEN p.presence = 'offline' THEN p.last_seen_at END) AS card
        FROM people AS p
    )
    SELECT jsonb_build_object(
        'directors', coalesce((SELECT jsonb_agg(card ORDER BY display_name, username) FROM cards
                               WHERE profile = 'diretor-financeiro'), '[]'::jsonb),
        'groups', coalesce((
            SELECT jsonb_agg(jsonb_build_object(
                'id', t.tenant_id, 'name', t.name, 'color', t.color,
                'leads', coalesce((SELECT jsonb_agg(card ORDER BY display_name, username) FROM cards
                                   WHERE tenant_id = t.tenant_id AND profile = 'lider'), '[]'::jsonb),
                'members', coalesce((SELECT jsonb_agg(card ORDER BY display_name, username) FROM cards
                                     WHERE tenant_id = t.tenant_id AND profile = 'contador'), '[]'::jsonb)
            ) ORDER BY t.name, t.tenant_id)
            FROM naap_portfolio.tenant AS t
            WHERE EXISTS (SELECT 1 FROM cards WHERE tenant_id = t.tenant_id AND profile <> 'diretor-financeiro')
        ), '[]'::jsonb),
        'generated_at', clock_timestamp());
$function$;

REVOKE ALL ON FUNCTION naap_auth.work_group(uuid), naap_auth.next_group_color(uuid), naap_auth.assign_group_color(),
    naap_auth.general_admin_set_group_color(text, uuid, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION naap_auth.general_admin_set_group_color(text, uuid, integer) TO naap_general_admin_api;
