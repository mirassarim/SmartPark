# SmartPark demo guide

Use the [setup steps](../README.md) before the demo. Open the [dashboard](http://localhost:8000), the [diagram](SmartPark-Architecture.pdf) and PowerShell. Allow 8 to 10 minutes.

## 1. Show the system · 1 minute

Run `docker compose ps -a`. Point to the API, PostgreSQL and NATS on the diagram.

> SmartPark helps drivers find a free spot. A driver can book it for a short time. A sensor tells us when a car arrives or leaves. What happens if two drivers want the same spot? Let me show you.

## 2. Book a spot · 2 minutes

Choose **Central Parking** and a free spot such as **A-01**. Click **Book spot**, **Car arrives**, **Cancel booking** and **Car leaves**. Pause after each step. Switch **Data source** to **Replica**. Book A-02 for five seconds and watch the event log.

> I cancelled the booking, but the car is still here. The spot becomes free when the car leaves. A booking can also end on its own. Here is the event in the log.

To show the last five bookings, run `docker compose exec primary psql -U smartpark -d smartpark`. At the SQL prompt, enter the lines below.

```sql
\pset pager off
SELECT lot_id, spot_id, status, hold_seconds
FROM reservations
ORDER BY created_at DESC
LIMIT 5;
```

Run the query again after a change. Look for `active`, `cancelled` or `expired`. Type `\q` to return to PowerShell.

## 3. Test one spot · 2 minutes

Check that B-11 is free. Run the commands one at a time.

```powershell
docker compose exec api python -m scripts.load --requests 1000 --concurrency 64
docker compose exec api python -m scripts.verify
Get-Content -Raw docs/inspect.sql | docker compose exec -T primary psql -U smartpark -d smartpark -v ON_ERROR_STOP=1
```

Check the counts before you say the result. The load test cancels the booking at the end.

> We sent 1,000 requests, up to 64 at a time. One request created a booking and got 201. The other 999 got 409 because the spot was already booked. The database locks this spot while it checks the booking. Other spots can still take bookings.

Show `FOR UPDATE` in [repository.py](../app/repository.py) and `one_active_reservation_per_spot` in [01-schema.sql](../db/01-schema.sql). In the SQL output, find `streaming`, the four partitions and the table used by the query.

## 4. Send a message twice · 1 minute

Run `docker compose exec api python -m scripts.replay`.

> A message can arrive twice. We use its ID to save it only once. We also keep messages with a wrong version in a separate table. This lets us check the problem later.

## 5. Stop and restart nodes · 2 to 4 minutes

Run `py -3 -m scripts.chaos` on Windows. Watch the leader change. Look for `503`, a waiting event and the final log entry. If you stop early, run `docker compose start nats1 nats2 nats3`.

> We have three NATS nodes. Two must agree to save a new message. This is called a quorum. When two nodes stop, the API cannot confirm a sensor reading. We can still book a spot because PostgreSQL works. It keeps the event until the broker is ready again.

For a team of two, one person can show bookings and SQL. The other can show messages and recovery. Both team members should know how a booking reaches the log.

## Exam checklist

| Topic | Points | What to show |
|---|---:|---|
| System architecture and foundations | 10 | Two API processes, shared sets of database connections and separate workers |
| Data models, query languages, storage and retrieval | 15 | Table links, SQL joins, query parameters, indexes and `EXPLAIN (ANALYZE, BUFFERS)` |
| Encoding and data formats | 5 | UTF-8 JSON, Pydantic checks, UUID strings, `version: 1` and ISO 8601 times with a time zone |
| Replication and partitioning | 10 | Replica status, four hash partitions, `tableoid` and three JetStream copies |
| Transactions and consistency | 15 | One booking, a row lock, a unique index and the outbox |
| Distributed systems | 10 | Timeouts, retries, late data and loss of a quorum |
| Event-driven architecture | 15 | Two message topics, saved reading positions and message checks |
| Working features | 10 | Book, cancel, wait for a booking to end and use the sensor |
| Demo and technical explanation | 10 | Show the results and explain the limits |
| **Total** | **100** | |

## How the data moves

### Bookings

A parking lot has many spots. Each spot has a key made of `lot_id` and `id`. The API starts a transaction at `READ COMMITTED`. It locks one row with `SELECT … FOR UPDATE`. It checks the database time, old bookings, the request key and the sensor state. A partial unique index allows only one `active` booking per spot.

The booking and its event go into the database together. If the transaction fails, both changes roll back. The event waits in a table called `outbox`. Cancelling a booking, ending it and updating a sensor all use the same spot lock.

The map shows **Occupied** first, then **Booked**, then **Free**. It checks the end time even if the expiry worker is still busy. The sensor cannot tell who owns the car.

### Sensor readings

The API checks the JSON and sends it to `parking.sensor.v1`. JetStream replies with a message number (PubAck). The `sensor_state` worker asks for messages and locks the spot. The key `(lot_id, event_id)` stops it from saving the same reading twice.

A higher `sequence` updates the spot and adds an outbox event in one transaction. A new reading with an old or equal number stays in `sensor_readings` as `stale`. This works even if the sensor clock is wrong.

### Event log

The relay uses `FOR UPDATE SKIP LOCKED` to pick a waiting event. Other workers can pick other rows. It sends the event to `parking.activity.v1` and sets `published_at` after the broker confirms it. The `activity_log` worker saves the event in `activity` and then sends a reply (ACK). Each worker group has its own saved position in the stream.

| What can go wrong? | How does SmartPark respond? |
|---|---|
| The relay stops before it marks an event as sent. | It tries again. JetStream checks `Nats-Msg-Id` for 120 seconds. Later, the unique event ID still stops a second log entry. |
| A worker saves data but stops before ACK. | The broker sends the message again. Database keys stop duplicate rows. |
| A message has bad JSON. | The worker saves the bytes, stream number and reason in `rejected_messages`. |
| The replica is slow. | The map may show old data. The primary checks each new booking. |
| The primary stops. | Writes and reads that need it stop. A person must manage the switch to another database. |

### Copies and partitions

PostgreSQL starts the replica with `pg_basebackup`. It sends changes through its write-ahead log (WAL). The primary can finish before the copy is ready. If we switch to a replica that is behind, we can lose recent changes.

PostgreSQL uses a hash of `lot_id` to put each reading in one of four parts. All four stay on the same primary. A query for one lot can skip the other three parts. An index on `(lot_id, spot_id, received_at DESC, event_id DESC)` helps find recent readings. To split lots across servers, we would also need rules to route each request to the right server.

JetStream uses Raft. The `SMARTPARK` stream and both saved consumers each have three copies. The stream, each consumer and the cluster settings can have different leaders. All nodes share one computer. If it fails, every node can stop. Disk settings also affect which recent messages survive a crash.

## Short answers for the exam

| Question | Answer |
|---|---|
| Why check the spot again? | The map can be old. The API locks the spot and checks it again. Sensor data can also arrive late. |
| What if I click twice? | With the same request key and time, I get the first booking back. A new key must pass the spot check. |
| Why use an outbox? | The API could stop after saving a booking. The outbox keeps the event safe for the relay. |
| Why use JSONB? | We use fixed columns for IDs, times and status. JSONB lets us store extra message fields. |
| How can we handle more users? | Add API processes and workers. Requests for the same spot still wait for its lock. |
| What would a public service need? | User accounts, booking owners, TLS, separate machines, backups, recovery tests, limits, monitoring and a plan for old data and database failure. |

## Further reading

- PostgreSQL. [Transaction Isolation](https://www.postgresql.org/docs/17/transaction-iso.html)
- PostgreSQL. [Table Partitioning](https://www.postgresql.org/docs/17/ddl-partitioning.html)
- PostgreSQL. [Log-Shipping Standby Servers](https://www.postgresql.org/docs/17/warm-standby.html)
- NATS. [JetStream](https://docs.nats.io/concepts/jetstream)
- NATS. [Replication and R=3](https://docs.nats.io/learn/clustering/replication-and-r3)
- NATS. [Pull consumers in depth](https://docs.nats.io/learn/jetstream/pull-consumers)
