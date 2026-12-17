# SmartPark test results

We ran these tests on 15 December 2026. All services ran on one computer with local ports. We used Python 3.12, two Uvicorn processes, PostgreSQL 17.12 with one read replica and three NATS Server 2.10.27 processes. We checked the Compose file with `docker compose config`. The tests ran outside Docker.

## Load tests

| Test | Requests | At the same time, up to | HTTP results | Requests per second | p95 |
|---|---:|---:|---|---:|---:|
| One spot, different keys | 100 | 32 | 1 × `201`, 99 × `409` | 703.1 | 52.8 ms |
| One spot, different keys | 1,000 | 64 | 1 × `201`, 999 × `409` | 948.1 | 103.6 ms |
| Sensors on eight spots | 400 | 32 | 400 × `202` | 1,485.2 | 37.2 ms |

**How to read the table.** In the second test, 95% of requests took 103.6 ms or less. This is the p95 time. Only one request booked the spot. The speed includes all conflict replies. Results can change with the computer, network and other work on the machine.

For sensors, we measured the time until JetStream confirmed each message over HTTP via the API. PostgreSQL had all 400 readings within 0.512 seconds of the start. We sent high sequence numbers first. Eight readings changed the map. The other 392 arrived late and stayed in the history. Each spot showed the reading with the highest number.

## Other checks

| Test | What happened |
|---|---|
| 16 requests with the same key | One got `201` and 15 got `200`. All had the same booking ID. A different time with that key gave `409`. |
| Car in a spot | The booking request got `409`. A late reading went into the history. The map kept the latest state. |
| Cancel and expire | A second cancel request returned `cancelled`. A five-second booking ended. We saw the event and booked the spot again. |
| Same event sent twice | Two messages shared one event ID. We found one sensor record and one event log entry. |
| Wrong message version | The worker saved the message in `rejected_messages` and confirmed it had handled the message. |
| Database copy | The booking appeared on the replica. `pg_stat_replication` showed `streaming / async`. The gap was 0 bytes when we checked. |
| Table partitions | `pg_partition_tree` showed four parts. The query for `lot_id = 2` used an index on `sensor_readings_p2`. |
| Leader stopped | We stopped `nats2`. The new leader was `nats1`. The API accepted a reading and the spot changed. |
| Two nodes stopped | A sensor request got `503`. A booking got `201`. Its event waited in the outbox. |
| Nodes came back | We sent the reading again with the same UUID. The worker handled it. The booking appeared once in the log. No events were left waiting. |
| Dashboard | In Chromium we booked and cancelled a spot, tested arrival and departure, and switched to the replica. At 390 px wide, the page fit the screen. |
