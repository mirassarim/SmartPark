-- Run on the primary after scripts.verify has written a few sensor records.
SELECT application_name, state, sync_state, replay_lsn,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS replay_lag_bytes
FROM pg_stat_replication;

SELECT relid::regclass AS relation, isleaf
FROM pg_partition_tree('sensor_readings') ORDER BY relid::regclass::text;

SELECT tableoid::regclass AS physical_partition, lot_id, count(*) AS readings
FROM sensor_readings GROUP BY 1, 2 ORDER BY 2;

EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
SELECT event_id, sequence, occupied, outcome
FROM sensor_readings
WHERE lot_id = 2 AND spot_id = 12
ORDER BY received_at DESC, event_id DESC LIMIT 25;

SELECT lot_id, spot_id, count(*) AS active_reservations
FROM reservations WHERE status = 'active'
GROUP BY lot_id, spot_id HAVING count(*) > 1;

SELECT count(*) FILTER (WHERE published_at IS NULL) AS waiting, count(*) AS total
FROM outbox;
