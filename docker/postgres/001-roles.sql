CREATE ROLE auvora_schema_owner LOGIN PASSWORD 'auvora_schema_owner';
CREATE ROLE auvora_app LOGIN PASSWORD 'auvora_app' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
CREATE ROLE auvora_backup LOGIN PASSWORD 'auvora_backup'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS;

GRANT CONNECT ON DATABASE auvora_wellness TO auvora_schema_owner, auvora_app, auvora_backup;
GRANT CREATE ON DATABASE auvora_wellness TO auvora_schema_owner;
GRANT ALL ON SCHEMA public TO auvora_schema_owner;
GRANT USAGE ON SCHEMA public TO auvora_app;
GRANT USAGE ON SCHEMA public TO auvora_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO auvora_backup;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO auvora_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE auvora_schema_owner IN SCHEMA public
    GRANT SELECT ON TABLES TO auvora_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE auvora_schema_owner IN SCHEMA public
    GRANT SELECT ON SEQUENCES TO auvora_backup;
