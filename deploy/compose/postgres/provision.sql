\getenv pass APP_PASSWORD
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app', :'pass')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'app') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'app', :'app')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'app') \gexec
