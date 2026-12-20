-- Sum only invoice balances whose two operands are known.
SELECT SUM(invoice_total - amount_paid) FROM invoices;
