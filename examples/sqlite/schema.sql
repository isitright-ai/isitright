CREATE TABLE invoices (
    invoice_id INTEGER PRIMARY KEY,
    region TEXT NOT NULL,
    invoice_total REAL CHECK (invoice_total >= 0),
    amount_paid REAL CHECK (amount_paid >= 0)
);
