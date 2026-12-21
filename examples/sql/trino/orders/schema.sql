CREATE TABLE orders (
    order_id BIGINT NOT NULL,
    customer VARCHAR,
    items ARRAY(ROW(sku VARCHAR, qty BIGINT)) NOT NULL
);
