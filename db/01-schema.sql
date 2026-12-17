BEGIN;

CREATE TABLE lots (
    id integer PRIMARY KEY CHECK (id > 0),
    name text NOT NULL
);

CREATE TABLE spots (
    lot_id integer REFERENCES lots(id),
    id integer CHECK (id > 0),
    label text NOT NULL,
    occupied boolean NOT NULL DEFAULT false,
    last_sensor_sequence bigint NOT NULL DEFAULT 0,
    last_observed_at timestamptz,
    PRIMARY KEY (lot_id, id),
    UNIQUE (lot_id, label)
);

CREATE TABLE reservations (
    lot_id integer NOT NULL,
    spot_id integer NOT NULL,
    id uuid DEFAULT gen_random_uuid(),
    request_key uuid NOT NULL,
    hold_seconds integer NOT NULL CHECK (hold_seconds BETWEEN 5 AND 900),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled', 'expired')),
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    closed_at timestamptz,
    PRIMARY KEY (lot_id, id),
    FOREIGN KEY (lot_id, spot_id) REFERENCES spots(lot_id, id),
    UNIQUE (lot_id, spot_id, request_key),
    CHECK ((status = 'active') = (closed_at IS NULL))
);

CREATE UNIQUE INDEX one_active_reservation_per_spot
    ON reservations (lot_id, spot_id) WHERE status = 'active';
CREATE INDEX reservation_expiry ON reservations (expires_at, lot_id, spot_id)
    WHERE status = 'active';

CREATE TABLE sensor_readings (
    lot_id integer NOT NULL,
    spot_id integer NOT NULL,
    event_id uuid NOT NULL,
    sequence bigint NOT NULL CHECK (sequence > 0),
    occupied boolean NOT NULL,
    observed_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome text NOT NULL CHECK (outcome IN ('applied', 'stale')),
    PRIMARY KEY (lot_id, event_id),
    FOREIGN KEY (lot_id, spot_id) REFERENCES spots (lot_id, id)
) PARTITION BY HASH (lot_id);

DO $$
BEGIN
    FOR remainder IN 0..3 LOOP
        EXECUTE format(
            'CREATE TABLE sensor_readings_p%s PARTITION OF sensor_readings
             FOR VALUES WITH (MODULUS 4, REMAINDER %s)', remainder, remainder
        );
    END LOOP;
END;
$$;

CREATE INDEX sensor_history ON sensor_readings (lot_id, spot_id, received_at DESC, event_id DESC);

CREATE TABLE outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL,
    lot_id integer NOT NULL,
    spot_id integer NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    published_at timestamptz,
    FOREIGN KEY (lot_id, spot_id) REFERENCES spots (lot_id, id)
);
CREATE INDEX outbox_pending ON outbox (created_at, id) WHERE published_at IS NULL;

CREATE TABLE activity (
    event_id uuid PRIMARY KEY,
    kind text NOT NULL,
    lot_id integer NOT NULL,
    spot_id integer NOT NULL,
    occurred_at timestamptz NOT NULL,
    payload jsonb NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX activity_recent ON activity (lot_id, occurred_at DESC, event_id DESC);

CREATE TABLE rejected_messages (
    stream_sequence bigint PRIMARY KEY,
    consumer text NOT NULL,
    reason text NOT NULL,
    payload bytea NOT NULL,
    rejected_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

INSERT INTO lots VALUES (1, 'Central Parking'), (2, 'Riverside Parking');
INSERT INTO spots (lot_id, id, label)
SELECT lots.id, spot, format('%s-%s', CASE lots.id WHEN 1 THEN 'A' ELSE 'B' END, lpad(spot::text, 2, '0'))
FROM lots CROSS JOIN generate_series(1, 12) AS spot;

COMMIT;
