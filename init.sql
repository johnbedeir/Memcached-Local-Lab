CREATE TABLE products (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    price_cents integer NOT NULL CHECK (price_cents >= 0)
);

INSERT INTO products (name, price_cents) VALUES
    ('Mechanical Keyboard', 7900),
    ('Wireless Mouse', 3500),
    ('USB-C Hub', 4900);
