-- Migration 002: Add updated_at to users and items
-- Run this inside PostgreSQL database: PMS_db

BEGIN;

ALTER TABLE users
    ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

ALTER TABLE items
    ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

UPDATE alembic_version
    SET version_num = '002_add_updated_at';

COMMIT;
