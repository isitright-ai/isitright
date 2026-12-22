SELECT o.order_id, i.sku
FROM orders AS o
LEFT JOIN UNNEST(o.items) AS i(sku, qty) ON TRUE
