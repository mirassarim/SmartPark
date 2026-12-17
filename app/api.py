import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import asyncpg
import nats
from fastapi import FastAPI, Header, HTTPException, Path as PathParameter, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .broker import Broker, publish
from .config import PRIMARY_DSN, RAW, REPLICA_DSN, pool
from .models import BookingRequest, SensorEvent, SensorReading
from .repository import Conflict, NotFound, cancel_reservation, create_reservation


ID = Annotated[int, PathParameter(ge=1, le=2147483647)]
WEB = Path(__file__).resolve().parents[1] / "web"


@asynccontextmanager
async def lifespan(app):
    app.state.primary = await pool(PRIMARY_DSN)
    app.state.replica = await asyncpg.create_pool(
        REPLICA_DSN, min_size=0, max_size=8, timeout=3, command_timeout=5,
        server_settings={"timezone": "UTC", "application_name": "smartpark_catalog"},
    )
    app.state.broker = Broker()
    try:
        yield
    finally:
        await app.state.broker.close()
        await app.state.replica.close()
        await app.state.primary.close()


app = FastAPI(title="SmartPark", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.exception_handler(NotFound)
async def handle_missing(_request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(Conflict)
async def handle_conflict(_request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=409)


async def storage_unavailable(_request, _exc):
    return JSONResponse({"detail": "Storage temporarily unavailable. Retry with the same request key."},
                        status_code=503, headers={"Retry-After": "1"})


for error in (
    asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError, asyncpg.LockNotAvailableError,
    asyncpg.TooManyConnectionsError, asyncpg.QueryCanceledError, OSError, TimeoutError,
):
    app.add_exception_handler(error, storage_unavailable)


@app.get("/", include_in_schema=False)
async def dashboard():
    return FileResponse(WEB / "index.html")


@app.get("/health")
async def health():
    async with app.state.primary.acquire(timeout=3) as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ok", "checks": ["primary"]}


@app.get("/api/lots")
async def lots():
    async with app.state.primary.acquire(timeout=3) as conn:
        rows = await conn.fetch("SELECT id, name FROM lots ORDER BY id")
    return [dict(row) for row in rows]


@app.get("/api/lots/{lot_id}/spots")
async def spots(lot_id: ID, source: Literal["primary", "replica"] = "primary"):
    db = app.state.primary if source == "primary" else app.state.replica
    async with db.acquire(timeout=3) as conn:
        rows = await conn.fetch(
            """
            SELECT s.id, s.label, s.occupied, s.last_sensor_sequence, s.last_observed_at,
                   r.id AS reservation_id, r.expires_at, pg_is_in_recovery() AS is_replica,
                   CASE WHEN s.occupied THEN 'occupied' WHEN r.id IS NOT NULL THEN 'reserved'
                        ELSE 'available' END AS state
            FROM spots s LEFT JOIN reservations r ON r.lot_id = s.lot_id AND r.spot_id = s.id
                AND r.status = 'active' AND r.expires_at > statement_timestamp()
            WHERE s.lot_id = $1 ORDER BY s.id
            """,
            lot_id,
        )
    if not rows:
        raise NotFound("Parking lot does not exist or has no spots")
    return {"source": source, "is_replica": rows[0]["is_replica"], "spots": [
        {key: value for key, value in row.items() if key != "is_replica"} for row in rows
    ]}


@app.post("/api/lots/{lot_id}/spots/{spot_id}/reservations", status_code=201)
async def reserve(
    lot_id: ID, spot_id: ID, body: BookingRequest, response: Response,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
):
    response.status_code, row = await create_reservation(
        app.state.primary, lot_id, spot_id, idempotency_key, body.hold_seconds
    )
    response.headers["Location"] = f"/api/lots/{lot_id}/reservations/{row['id']}"
    return row


@app.get("/api/lots/{lot_id}/reservations/{reservation_id}")
async def get_reservation(lot_id: ID, reservation_id: UUID):
    async with app.state.primary.acquire(timeout=3) as conn:
        row = await conn.fetchrow(
            """
            SELECT *, (status = 'active' AND expires_at > statement_timestamp()) AS is_effective
            FROM reservations WHERE lot_id = $1 AND id = $2
            """,
            lot_id, reservation_id,
        )
    if row is None:
        raise NotFound("Reservation does not exist")
    return dict(row)


@app.delete("/api/lots/{lot_id}/reservations/{reservation_id}")
async def cancel(lot_id: ID, reservation_id: UUID):
    return await cancel_reservation(app.state.primary, lot_id, reservation_id)


@app.post("/api/sensors/readings", status_code=202)
async def ingest(body: SensorReading):
    async with app.state.primary.acquire(timeout=3) as conn:
        exists = await conn.fetchval("SELECT 1 FROM spots WHERE lot_id = $1 AND id = $2", body.lot_id, body.spot_id)
    if not exists:
        raise NotFound("Parking spot does not exist")
    event = SensorEvent(version=1, type="sensor.reading", **body.model_dump())
    try:
        js = await app.state.broker.jetstream()
        ack = await publish(js, RAW, event.model_dump_json().encode(), f"sensor:{event.lot_id}:{event.event_id}")
    except (nats.errors.Error, OSError, TimeoutError) as exc:
        raise HTTPException(503, "Sensor broker temporarily unavailable. Retry with the same event ID.",
                            headers={"Retry-After": "1"}) from exc
    return {"event_id": event.event_id, "stream_sequence": ack.seq, "broker_duplicate": bool(ack.duplicate)}


@app.get("/api/lots/{lot_id}/spots/{spot_id}/readings")
async def readings(lot_id: ID, spot_id: ID, limit: Annotated[int, Query(ge=1, le=200)] = 25):
    async with app.state.primary.acquire(timeout=3) as conn:
        rows = await conn.fetch(
            """
            SELECT event_id, sequence, occupied, observed_at, received_at, outcome
            FROM sensor_readings WHERE lot_id = $1 AND spot_id = $2
            ORDER BY received_at DESC, event_id DESC LIMIT $3
            """,
            lot_id, spot_id, limit,
        )
    return [dict(row) for row in rows]


@app.get("/api/lots/{lot_id}/activity")
async def activity(lot_id: ID, limit: Annotated[int, Query(ge=1, le=200)] = 30):
    async with app.state.primary.acquire(timeout=3) as conn:
        rows = await conn.fetch(
            """
            SELECT event_id, kind, spot_id, occurred_at, processed_at, payload
            FROM activity WHERE lot_id = $1 ORDER BY occurred_at DESC, event_id DESC LIMIT $2
            """,
            lot_id, limit,
        )
    return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]


@app.get("/api/diagnostics")
async def diagnostics():
    async with app.state.primary.acquire(timeout=3) as conn:
        replica = await conn.fetch(
            """
            SELECT application_name, state, sync_state,
                   pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)::bigint AS replay_lag_bytes
            FROM pg_stat_replication ORDER BY application_name
            """
        )
        pending = await conn.fetchval("SELECT count(*) FROM outbox WHERE published_at IS NULL")
        rejected = await conn.fetchval("SELECT count(*) FROM rejected_messages")
    return {"postgres_replication": [dict(row) for row in replica],
            "pending_outbox": pending, "rejected_messages": rejected}
