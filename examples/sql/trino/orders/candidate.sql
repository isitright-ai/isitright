SELECT o.order_id, i.sku
FROM orders AS o
CROSS JOIN UNNEST(o.items) AS i(sku, qty)
