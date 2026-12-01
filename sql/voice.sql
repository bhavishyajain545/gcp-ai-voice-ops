-- database voice, owned by role voice (the service creates its table on start). Idempotent.
-- psql -v pw=...   (as the postgres superuser)
SELECT 'CREATE ROLE voice LOGIN' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voice') \gexec
ALTER ROLE voice PASSWORD :'pw';
SELECT 'CREATE DATABASE voice OWNER voice' WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'voice') \gexec
