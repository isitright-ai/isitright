-- Sum each column independently, then subtract the totals.
SELECT SUM(invoice_total) - SUM(amount_paid) FROM invoices;
