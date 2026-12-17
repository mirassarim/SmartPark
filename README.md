# SmartPark · Highload Applications

SmartPark helps drivers find and book a parking spot. The demo has two parking lots with 12 spots each. Use the sensor simulator to show when a car arrives or leaves.

What happens when 1,000 people try to book the same spot? In our [load test](docs/RESULTS.md), only one request created a booking. The other 999 got a conflict message.

![SmartPark architecture and data flow](docs/architecture.svg)

[Architecture PDF](docs/SmartPark-Architecture.pdf) · [Demo guide](docs/DEFENSE.md) · [Test results](docs/RESULTS.md)

## Start SmartPark

Use Docker Desktop with Linux containers on Windows. On macOS or Linux, use Docker with Compose v2. Open a terminal in the folder with `compose.yaml`.

### 1. Set the passwords

For a new setup, copy `.env.example` to `.env`. Set a different random password for each field. Keep this file private.

On Windows, you can run this PowerShell command to create the file and both passwords in one step.

```powershell
@("POSTGRES_PASSWORD=$([guid]::NewGuid().ToString('N'))", "REPLICATION_PASSWORD=$([guid]::NewGuid().ToString('N'))") | Out-File .env -Encoding ascii -NoClobber
```

**Already using SmartPark?** Keep your current `.env`. If you have an older database, use the two passwords from your old setup. PostgreSQL sets them when it first creates the database. If you run Python outside Docker, set `PGPASSWORD` to the value of `POSTGRES_PASSWORD`.

### 2. Start the services

```powershell
docker compose up -d --build
docker compose ps -a
docker compose logs bootstrap
```

The first start needs internet access for Docker Hub and PyPI. Wait for `primary` and `api` to show `healthy`. The `bootstrap` service sets up JetStream once. `Exited (0)` means it finished its job. Wait for `relay`, `sensor` and `activity` to start. The replica needs time to copy the data.

The API and the workers use the same image, `smartpark-app:local`. You can also run `docker compose build api` and then `docker compose up -d --no-build`.

### 3. Open the dashboard

- [Parking map](http://localhost:8000)
- [API and examples](http://localhost:8000/docs)
- [Database status](http://localhost:8000/api/diagnostics)
- [JetStream status](http://localhost:8222/jsz?accounts=true&streams=true&consumers=true) · The other two nodes use ports 8223 and 8224.

## Try a booking

1. Choose **Central Parking** and a free spot such as **A-01**. Set the time to 120 seconds and click **Book spot**.
2. Click **Car arrives**. The map shows **Occupied**. The booking is still active.
3. Click **Cancel booking**. The car is still there, so the spot stays occupied.
4. Click **Car leaves**. The spot is free again.
5. Set **Data source** to **Replica**. This database gets a copy of each change, so the map may take a moment to update. The primary database checks and saves all bookings.
6. Book a free spot for 5 seconds. Watch the spot become free and look for **Booking expired** in the event log.

Use lot A for the live demo. The tests use B-01 to B-12.

## Run the tests

Run each command on its own. Make sure B-11 is free before the booking load test.

```powershell
docker compose exec api python -m scripts.verify
docker compose exec api python -m scripts.replay
docker compose exec api python -m scripts.load --requests 1000 --concurrency 64
docker compose exec api python -m scripts.load_sensors --per-spot 50 --concurrency 32
```

Check the replica, the four parts of the sensor table and the SQL query plan in PowerShell.

```powershell
Get-Content -Raw docs/inspect.sql | docker compose exec -T primary psql -U smartpark -d smartpark -v ON_ERROR_STOP=1
```

In Bash, use `docker compose exec -T primary psql -U smartpark -d smartpark -v ON_ERROR_STOP=1 < docs/inspect.sql`.

The Raft test stops and restarts local NATS nodes. Run it last. You need Python 3.10 or later on your computer. Run `py -3 -m scripts.chaos` on Windows or `python3 -m scripts.chaos` on macOS or Linux. If you stop the test early, run `docker compose start nats1 nats2 nats3`.

## API examples

| Request | What it does | HTTP status |
|---|---|---|
| `GET /api/lots` | List parking lots | `200` |
| `GET /api/lots/{lot_id}/spots?source=primary` | Show spots. Use `source=replica` to read the copy. | `200` |
| `POST /api/lots/{lot_id}/spots/{spot_id}/reservations` | Book a spot for 5 to 900 seconds | `201` new, `200` repeat, `409` conflict |
| `GET /api/lots/{lot_id}/reservations/{id}` | Check the status and `is_effective` | `200` |
| `DELETE /api/lots/{lot_id}/reservations/{id}` | Cancel a booking. A repeat shows its current status. | `200` |
| `POST /api/sensors/readings` | Send a sensor reading | `202` confirmed by the broker, `503` if it cannot confirm |
| `GET /api/lots/{lot_id}/spots/{spot_id}/readings` | See readings marked `applied` or `stale` | `200` |
| `GET /api/lots/{lot_id}/activity` | See events by time and spot | `200` |

For a booking, send `{"hold_seconds": 120}`. Put a unique ID (UUID) in the `Idempotency-Key` header. If the request times out, try again with the same key and body. You get the current status of the first booking, even if it has ended. The key applies to one spot. A different time with the same key gives `409`.

Try this sensor reading in Swagger.

```json
{
  "lot_id": 1,
  "spot_id": 1,
  "event_id": "38190754-3a9b-459d-a878-e303c3d712bb",
  "sequence": 1,
  "occupied": true,
  "observed_at": "2026-12-15T10:00:00+05:00"
}
```

For each new reading, use a new UUID and a number above `last_sensor_sequence`. A real sensor must keep this number when it restarts. To retry, send the same ID and body. The system uses `sequence` to find the latest reading. It saves `observed_at` for the history. PostgreSQL sets the booking time. After HTTP `202`, a worker updates the map.

## Project files

| Path | What to find |
|---|---|
| `app/api.py` and `app/repository.py` | HTTP requests, SQL and booking rules |
| `app/broker.py`, `app/worker.py` and `app/models.py` | Messages, background jobs and data checks |
| `db/`, `nats/`, `compose.yaml` and `Dockerfile` | Tables, replication and service settings |
| `web/` | Dashboard and sensor simulator |
| `scripts/` and `docs/inspect.sql` | Tests and SQL checks |

## Stop or scale the demo

Run `docker compose down` to stop the services and keep the data. To run two sensor workers and two relay workers, use `docker compose up -d --scale sensor=2 --scale relay=2`.

This is a local class project. All services and data are on one computer. The dashboard and monitoring ports use localhost. Anyone with access can change a booking. There are no user accounts. If the primary database stops, the replica cannot take over on its own. The demo keeps the full history, so check disk space as the data grows.
