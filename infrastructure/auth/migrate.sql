\set ON_ERROR_STOP on

BEGIN;
SELECT pg_advisory_xact_lock(737773730003::bigint);
SET LOCAL search_path TO pg_catalog, naap_portfolio;
SET LOCAL password_encryption TO 'scram-sha-256';

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 2
) AS auth_v2_applied \gset

\if :auth_v2_applied
    \echo Migration 0002 already applied.
\else
    \getenv auth_db_password NAAP_AUTH_DB_PASSWORD

    CREATE ROLE naap_portfolio_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
        NOREPLICATION NOBYPASSRLS;
    ALTER ROLE naap_portfolio_api PASSWORD :'auth_db_password';
    GRANT naap_portfolio_runtime TO naap_portfolio_api WITH INHERIT FALSE, SET TRUE;

    CREATE SCHEMA naap_auth;
    REVOKE ALL ON SCHEMA naap_auth FROM PUBLIC;

    CREATE TABLE naap_auth.credential (
        username text PRIMARY KEY CHECK (username ~ '^[a-z0-9][a-z0-9._-]{2,63}$'),
        tenant_id uuid NOT NULL,
        account_id uuid NOT NULL,
        password_hash text NOT NULL,
        enabled boolean NOT NULL DEFAULT true,
        UNIQUE (tenant_id, account_id),
        FOREIGN KEY (tenant_id, account_id) REFERENCES naap_portfolio.account (tenant_id, account_id)
    );

    CREATE TABLE naap_auth.session (
        token_digest text PRIMARY KEY CHECK (token_digest ~ '^[0-9a-f]{64}$'),
        username text NOT NULL REFERENCES naap_auth.credential,
        expires_at timestamptz NOT NULL
    );

    CREATE INDEX session_expiration ON naap_auth.session (expires_at);

    GRANT USAGE ON SCHEMA naap_auth TO naap_portfolio_api;
    GRANT SELECT ON naap_auth.credential TO naap_portfolio_api;
    GRANT SELECT, INSERT, DELETE ON naap_auth.session TO naap_portfolio_api;
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (2);
    \unset auth_db_password
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 3
) AS auth_v3_applied \gset

\if :auth_v3_applied
    \echo Migration 0003 already applied.
\else
    ALTER TABLE naap_auth.credential ADD COLUMN temporary_admin_until timestamptz;

    CREATE TABLE naap_auth.demo_group (
        owner_username text NOT NULL REFERENCES naap_auth.credential,
        normalized_name text NOT NULL,
        tenant_id uuid PRIMARY KEY REFERENCES naap_portfolio.tenant,
        UNIQUE (owner_username, normalized_name)
    );

    CREATE FUNCTION naap_auth.require_demo_admin(session_digest text)
        RETURNS naap_auth.credential
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
    AS $function$
    DECLARE
        actor naap_auth.credential;
    BEGIN
        SELECT c.* INTO actor
        FROM naap_auth.credential AS c JOIN naap_auth.session AS s USING (username)
        WHERE s.token_digest = session_digest AND s.expires_at > clock_timestamp()
          AND c.enabled AND c.temporary_admin_until > clock_timestamp()
        FOR UPDATE OF c;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Temporary administrator required' USING ERRCODE = '42501';
        END IF;
        RETURN actor;
    END;
    $function$;

    CREATE FUNCTION naap_auth.list_demo_groups(session_digest text)
        RETURNS TABLE (id uuid, name text, members bigint, expires_at timestamptz)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
    AS $function$
    DECLARE
        actor naap_auth.credential := naap_auth.require_demo_admin(session_digest);
    BEGIN
        RETURN QUERY
        SELECT t.tenant_id, t.name, count(c.username), actor.temporary_admin_until
        FROM (SELECT 1) AS anchor
        LEFT JOIN naap_auth.demo_group AS g ON g.owner_username = actor.username
        LEFT JOIN naap_portfolio.tenant AS t USING (tenant_id)
        LEFT JOIN naap_auth.credential AS c USING (tenant_id)
        GROUP BY t.tenant_id, t.name
        ORDER BY t.name, t.tenant_id;
    END;
    $function$;

    CREATE FUNCTION naap_auth.create_demo_group(session_digest text, group_name text)
        RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
    AS $function$
    DECLARE
        actor naap_auth.credential := naap_auth.require_demo_admin(session_digest);
        new_tenant uuid;
    BEGIN
        INSERT INTO naap_portfolio.tenant (name) VALUES (group_name) RETURNING tenant_id INTO new_tenant;
        INSERT INTO naap_auth.demo_group (owner_username, normalized_name, tenant_id)
        VALUES (actor.username, lower(group_name), new_tenant);
        INSERT INTO naap_portfolio.audit_event
            (tenant_id, actor_account_id, action, resource_type, resource_key, outcome)
        VALUES (actor.tenant_id, actor.account_id, 'group.created', 'tenant', new_tenant::text, 'success');
        RETURN new_tenant;
    END;
    $function$;

    CREATE FUNCTION naap_auth.create_demo_account(
        session_digest text, target_tenant uuid, new_username text, person_name text, stored_password text
    ) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
    AS $function$
    DECLARE
        actor naap_auth.credential := naap_auth.require_demo_admin(session_digest);
        new_account uuid;
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM naap_auth.demo_group
            WHERE tenant_id = target_tenant AND owner_username = actor.username
        ) THEN
            RAISE EXCEPTION 'Group outside scope' USING ERRCODE = '42501';
        END IF;
        INSERT INTO naap_portfolio.account (tenant_id, display_name)
        VALUES (target_tenant, person_name) RETURNING account_id INTO new_account;
        INSERT INTO naap_auth.credential (username, tenant_id, account_id, password_hash)
        VALUES (new_username, target_tenant, new_account, stored_password);
        INSERT INTO naap_portfolio.audit_event
            (tenant_id, actor_account_id, action, resource_type, resource_key, outcome)
        VALUES (actor.tenant_id, actor.account_id, 'account.created', 'account', new_account::text, 'success');
    END;
    $function$;

    REVOKE ALL ON FUNCTION naap_auth.require_demo_admin(text), naap_auth.list_demo_groups(text),
        naap_auth.create_demo_group(text, text),
        naap_auth.create_demo_account(text, uuid, text, text, text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION naap_auth.list_demo_groups(text), naap_auth.create_demo_group(text, text),
        naap_auth.create_demo_account(text, uuid, text, text, text) TO naap_portfolio_api;
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (3);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 4
) AS auth_v4_applied \gset

\if :auth_v4_applied
    \echo Migration 0004 already applied.
\else
    \ir general_admin.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (4);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 5
) AS auth_v5_applied \gset

\if :auth_v5_applied
    \echo Migration 0005 already applied.
\else
    \ir notification_preferences.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (5);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 6
) AS auth_v6_applied \gset

\if :auth_v6_applied
    \echo Migration 0006 already applied.
\else
    \ir portfolio_notes.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (6);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 7
) AS auth_v7_applied \gset

\if :auth_v7_applied
    \echo Migration 0007 already applied.
\else
    \ir monitoring.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (7);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 8
) AS auth_v8_applied \gset

\if :auth_v8_applied
    \echo Migration 0008 already applied.
\else
    \ir staff_roles.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (8);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 9
) AS auth_v9_applied \gset

\if :auth_v9_applied
    \echo Migration 0009 already applied.
\else
    \ir credential_lifecycle.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (9);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 10
) AS auth_v10_applied \gset

\if :auth_v10_applied
    \echo Migration 0010 already applied.
\else
    \ir workspace.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (10);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 11
) AS auth_v11_applied \gset

\if :auth_v11_applied
    \echo Migration 0011 already applied.
\else
    \ir notifications.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (11);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 12
) AS auth_v12_applied \gset

\if :auth_v12_applied
    \echo Migration 0012 already applied.
\else
    \ir group_map.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (12);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 13
) AS auth_v13_applied \gset

\if :auth_v13_applied
    \echo Migration 0013 already applied.
\else
    \ir password_change.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (13);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 14
) AS auth_v14_applied \gset

\if :auth_v14_applied
    \echo Migration 0014 already applied.
\else
    \ir admin_password.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (14);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 15
) AS auth_v15_applied \gset

\if :auth_v15_applied
    \echo Migration 0015 already applied.
\else
    \ir cnpj_directory.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (15);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 16
) AS auth_v16_applied \gset

\if :auth_v16_applied
    \echo Migration 0016 already applied.
\else
    \ir activity_log.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (16);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 17
) AS auth_v17_applied \gset

\if :auth_v17_applied
    \echo Migration 0017 already applied.
\else
    \ir admin_own_password.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (17);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 18
) AS auth_v18_applied \gset

\if :auth_v18_applied
    \echo Migration 0018 already applied.
\else
    \ir backup.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (18);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 19
) AS auth_v19_applied \gset

\if :auth_v19_applied
    \echo Migration 0019 already applied.
\else
    \ir delete_account.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (19);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 20
) AS auth_v20_applied \gset

\if :auth_v20_applied
    \echo Migration 0020 already applied.
\else
    \ir purchase_review.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (20);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 21
) AS auth_v21_applied \gset

\if :auth_v21_applied
    \echo Migration 0021 already applied.
\else
    \ir balance_analysis.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (21);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 22
) AS auth_v22_applied \gset

\if :auth_v22_applied
    \echo Migration 0022 already applied.
\else
    \ir suggestions.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (22);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 23
) AS auth_v23_applied \gset

\if :auth_v23_applied
    \echo Migration 0023 already applied.
\else
    \ir routines.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (23);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 24
) AS auth_v24_applied \gset

\if :auth_v24_applied
    \echo Migration 0024 already applied.
\else
    \ir client_lifecycle.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (24);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 25
) AS auth_v25_applied \gset

\if :auth_v25_applied
    \echo Migration 0025 already applied.
\else
    \ir ai_usage.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (25);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 26
) AS auth_v26_applied \gset

\if :auth_v26_applied
    \echo Migration 0026 already applied.
\else
    \ir balance_notes.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (26);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 27
) AS auth_v27_applied \gset

\if :auth_v27_applied
    \echo Migration 0027 already applied.
\else
    \ir notice_archive.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (27);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 28
) AS auth_v28_applied \gset

\if :auth_v28_applied
    \echo Migration 0028 already applied.
\else
    \ir explanatory_notes.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (28);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 29
) AS auth_v29_applied \gset

\if :auth_v29_applied
    \echo Migration 0029 already applied.
\else
    \ir access_profiles.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (29);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 30
) AS auth_v30_applied \gset

\if :auth_v30_applied
    \echo Migration 0030 already applied.
\else
    \ir org_chart.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (30);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 31
) AS auth_v31_applied \gset

\if :auth_v31_applied
    \echo Migration 0031 already applied.
\else
    \ir director_scope.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (31);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 32
) AS auth_v32_applied \gset

\if :auth_v32_applied
    \echo Migration 0032 already applied.
\else
    \ir presence_login.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (32);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 33
) AS auth_v33_applied \gset

\if :auth_v33_applied
    \echo Migration 0033 already applied.
\else
    \ir team_templates.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (33);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 34
) AS auth_v34_applied \gset

\if :auth_v34_applied
    \echo Migration 0034 already applied.
\else
    \ir notification_catalog.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (34);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 35
) AS auth_v35_applied \gset

\if :auth_v35_applied
    \echo Migration 0035 already applied.
\else
    \ir fiscal_monitor.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (35);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 36
) AS auth_v36_applied \gset

\if :auth_v36_applied
    \echo Migration 0036 already applied.
\else
    \ir directorate.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (36);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 37
) AS auth_v37_applied \gset

\if :auth_v37_applied
    \echo Migration 0037 already applied.
\else
    \ir note_outside.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (37);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 38
) AS auth_v38_applied \gset

\if :auth_v38_applied
    \echo Migration 0038 already applied.
\else
    \ir admin_console.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (38);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 39
) AS auth_v39_applied \gset

\if :auth_v39_applied
    \echo Migration 0039 already applied.
\else
    \ir balance_notes_link.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (39);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 40
) AS auth_v40_applied \gset

\if :auth_v40_applied
    \echo Migration 0040 already applied.
\else
    \ir admin_log_filters.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (40);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 41
) AS auth_v41_applied \gset

\if :auth_v41_applied
    \echo Migration 0041 already applied.
\else
    \ir director_portfolio.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (41);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 42
) AS auth_v42_applied \gset

\if :auth_v42_applied
    \echo Migration 0042 already applied.
\else
    \ir client_panel.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (42);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 43
) AS auth_v43_applied \gset

\if :auth_v43_applied
    \echo Migration 0043 already applied.
\else
    \ir client_alert_mute.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (43);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 44
) AS auth_v44_applied \gset

\if :auth_v44_applied
    \echo Migration 0044 already applied.
\else
    \ir client_panel_open.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (44);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 45
) AS auth_v45_applied \gset

\if :auth_v45_applied
    \echo Migration 0045 already applied.
\else
    \ir activity_filters.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (45);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 46
) AS auth_v46_applied \gset

\if :auth_v46_applied
    \echo Migration 0046 already applied.
\else
    \ir group_edit.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (46);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 47
) AS auth_v47_applied \gset

\if :auth_v47_applied
    \echo Migration 0047 already applied.
\else
    \ir member_move_data.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (47);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 48
) AS auth_v48_applied \gset

\if :auth_v48_applied
    \echo Migration 0048 already applied.
\else
    \ir reinf_check.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (48);
\endif

SELECT EXISTS (
    SELECT 1 FROM naap_portfolio.schema_migration WHERE version = 49
) AS auth_v49_applied \gset

\if :auth_v49_applied
    \echo Migration 0049 already applied.
\else
    \ir group_colors.sql
    INSERT INTO naap_portfolio.schema_migration (version) VALUES (49);
\endif





COMMIT;
