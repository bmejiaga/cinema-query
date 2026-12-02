-- Creates a database user for the web app that can ONLY read the five project tables.
--
-- Run once, as your normal database user, against the project database:
--     psql cinema_test -f sql/create_agent_role.sql
--
-- Re-run it any time you reload the data: schema.sql drops and recreates the tables,
-- which removes the permissions granted here.
--
-- The password below is for a local demo only. Change it if you like and keep it
-- in sync with DATABASE_URL in your .env file.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cinema_agent') THEN
        CREATE ROLE cinema_agent LOGIN PASSWORD 'cinema_agent_pw'
            NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

ALTER ROLE cinema_agent SET default_transaction_read_only = on;
ALTER ROLE cinema_agent SET statement_timeout = '5s';

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO cinema_agent', current_database());
END
$$;

GRANT USAGE ON SCHEMA public TO cinema_agent;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM cinema_agent;
GRANT SELECT ON title, genre, title_genre, people, credits TO cinema_agent;
