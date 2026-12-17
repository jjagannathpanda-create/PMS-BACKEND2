-- PharmaCore MS: Initial 6-Table Schema + Alembic Version Sync
-- Run this inside PostgreSQL database: pharmacy_db

BEGIN;

CREATE TYPE user_role AS ENUM ('admin', 'pharmacist');
CREATE TYPE payment_method AS ENUM ('cash', 'upi', 'card');
CREATE TYPE import_type AS ENUM ('item_master', 'stock_update');

CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    email VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role user_role NOT NULL DEFAULT 'pharmacist',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX ix_users_email ON users (email);

CREATE TABLE items (
    id SERIAL PRIMARY KEY,
    sku VARCHAR(64) NOT NULL,
    name VARCHAR(200) NOT NULL,
    generic_name VARCHAR(200),
    category VARCHAR(100),
    manufacturer VARCHAR(150),
    unit VARCHAR(40) NOT NULL DEFAULT 'Strip',
    mrp NUMERIC(10, 2) NOT NULL,
    sale_price NUMERIC(10, 2) NOT NULL,
    tax_percent NUMERIC(5, 2) NOT NULL DEFAULT 0.00,
    reorder_level INTEGER NOT NULL DEFAULT 10,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX ix_items_sku ON items (sku);
CREATE INDEX ix_items_name ON items (name);

CREATE TABLE stock_batches (
    id SERIAL PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    batch_number VARCHAR(80) NOT NULL,
    expiry_date DATE NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 0,
    purchase_price NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_item_batch_number UNIQUE (item_id, batch_number),
    CONSTRAINT ck_stock_batch_non_negative CHECK (quantity >= 0)
);
CREATE INDEX ix_stock_batches_item_id ON stock_batches (item_id);
CREATE INDEX ix_stock_batches_expiry_date ON stock_batches (expiry_date);

CREATE TABLE invoices (
    id SERIAL PRIMARY KEY,
    invoice_number VARCHAR(40) NOT NULL,
    customer_name VARCHAR(120) NOT NULL DEFAULT 'Walk-in Customer',
    customer_phone VARCHAR(20),
    pharmacist_id INTEGER NOT NULL REFERENCES users(id),
    subtotal NUMERIC(12, 2) NOT NULL,
    tax_total NUMERIC(12, 2) NOT NULL,
    discount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    grand_total NUMERIC(12, 2) NOT NULL,
    payment_method payment_method NOT NULL DEFAULT 'cash',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX ix_invoices_invoice_number ON invoices (invoice_number);
CREATE INDEX ix_invoices_pharmacist_id ON invoices (pharmacist_id);
CREATE INDEX ix_invoices_created_at ON invoices (created_at);

CREATE TABLE invoice_items (
    id SERIAL PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES items(id),
    batch_id INTEGER NOT NULL REFERENCES stock_batches(id),
    quantity INTEGER NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL,
    tax_amount NUMERIC(10, 2) NOT NULL,
    line_total NUMERIC(12, 2) NOT NULL
);
CREATE INDEX ix_invoice_items_invoice_id ON invoice_items (invoice_id);
CREATE INDEX ix_invoice_items_item_id ON invoice_items (item_id);
CREATE INDEX ix_invoice_items_batch_id ON invoice_items (batch_id);

CREATE TABLE import_logs (
    id SERIAL PRIMARY KEY,
    uploaded_by INTEGER NOT NULL REFERENCES users(id),
    import_type import_type NOT NULL,
    filename VARCHAR(255) NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    success_rows INTEGER NOT NULL DEFAULT 0,
    failed_rows INTEGER NOT NULL DEFAULT 0,
    errors_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_import_logs_uploaded_by ON import_logs (uploaded_by);

-- Keep Alembic in sync with this manual schema creation
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);
INSERT INTO alembic_version (version_num) VALUES ('001_initial_schema');

COMMIT;
