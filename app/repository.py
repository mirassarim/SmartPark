import json
from datetime import timedelta
from uuid import UUID

import asyncpg

from .models import ActivityEvent, SensorEvent


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


async def lock_spot(conn, lot_id, spot_id):
    spot = await conn.fetchrow(
        "SELECT * FROM spots WHERE lot_id = $1 AND id = $2 FOR UPDATE", lot_id, spot_id
    )
    if spot is None:
        raise NotFound("Parking spot does not exist")
    return spot


async def add_event(conn, kind, lot_id, spot_id, data):
    await conn.execute(
        "INSERT INTO outbox (kind, lot_id, spot_id, payload) VALUES ($1, $2, $3, $4)",
        kind, lot_id, spot_id, json.dumps(data),
    )


async def close_reservation(conn, row, status, when):
    closed = await conn.fetchrow(
        """
        UPDATE reservations SET status = $3, closed_at = $4
        WHERE lot_id = $1 AND id = $2 RETURNING *
        """,
        row["lot_id"], row["id"], status, when,
    )
    await add_event(conn, f"reservation.{status}", row["lot_id"], row["spot_id"], {
        "reservation_id": str(row["id"]),
    })
    return closed


async def expire_if_due(conn, lot_id, spot_id, now):
    row = await conn.fetchrow(
        """
        SELECT * FROM reservations
        WHERE lot_id = $1 AND spot_id = $2 AND status = 'active' AND expires_at <= $3
        """,
        lot_id, spot_id, now,
    )
    if row:
        await close_reservation(conn, row, "expired", now)


async def create_reservation(db, lot_id: int, spot_id: int, key: UUID, seconds: int):
    async with db.acquire(timeout=3) as conn, conn.transaction():
        spot = await lock_spot(conn, lot_id, spot_id)
        now = await conn.fetchval("SELECT clock_timestamp()")
        await expire_if_due(conn, lot_id, spot_id, now)

        previous = await conn.fetchrow(
            "SELECT * FROM reservations WHERE lot_id = $1 AND spot_id = $2 AND request_key = $3",
            lot_id, spot_id, key,
        )
        if previous:
            if previous["hold_seconds"] == seconds:
                result = (200, previous)
            else:
                result = (409, "Idempotency-Key already used with a different hold duration")
        elif spot["occupied"]:
            result = (409, "Spot is physically occupied")
        elif await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM reservations WHERE lot_id = $1 AND spot_id = $2 AND status = 'active')",
            lot_id, spot_id,
        ):
            result = (409, "Spot already has an active reservation")
        else:
            row = await conn.fetchrow(
                """
                INSERT INTO reservations (lot_id, spot_id, request_key, hold_seconds, created_at, expires_at)
                VALUES ($1, $2, $3, $4, $5, $6) RETURNING *
                """,
                lot_id, spot_id, key, seconds, now, now + timedelta(seconds=seconds),
            )
            await add_event(conn, "reservation.created", lot_id, spot_id, {
                "reservation_id": str(row["id"]), "expires_at": row["expires_at"].isoformat(),
            })
            result = (201, row)
    status, value = result
    if status == 409:
        raise Conflict(value)
    return status, dict(value)


async def cancel_reservation(db, lot_id, reservation_id):
    async with db.acquire(timeout=3) as conn, conn.transaction():
        spot_id = await conn.fetchval(
            "SELECT spot_id FROM reservations WHERE lot_id = $1 AND id = $2", lot_id, reservation_id
        )
        if spot_id is None:
            raise NotFound("Reservation does not exist")
        await lock_spot(conn, lot_id, spot_id)
        now = await conn.fetchval("SELECT clock_timestamp()")
        await expire_if_due(conn, lot_id, spot_id, now)

        row = await conn.fetchrow(
            "SELECT * FROM reservations WHERE lot_id = $1 AND id = $2", lot_id, reservation_id
        )
        if row["status"] == "active":
            row = await close_reservation(conn, row, "cancelled", now)
        return dict(row)


async def sweep_expired(db):
    async with db.acquire(timeout=3) as conn, conn.transaction():
        now = await conn.fetchval("SELECT clock_timestamp()")
        candidates = await conn.fetch(
            """
            SELECT DISTINCT lot_id, spot_id FROM (
                SELECT lot_id, spot_id FROM reservations
                WHERE status = 'active' AND expires_at <= $1 ORDER BY expires_at LIMIT 64
            ) candidates ORDER BY lot_id, spot_id
            """,
            now,
        )
        for candidate in candidates:
            lot_id, spot_id = candidate.values()
            locked = await conn.fetchval(
                "SELECT 1 FROM spots WHERE lot_id = $1 AND id = $2 FOR UPDATE SKIP LOCKED",
                lot_id, spot_id,
            )
            if locked:
                await expire_if_due(conn, lot_id, spot_id, now)


async def apply_sensor(db, event: SensorEvent):
    async with db.acquire(timeout=3) as conn, conn.transaction():
        spot = await lock_spot(conn, event.lot_id, event.spot_id)
        is_newer = event.sequence > spot["last_sensor_sequence"]
        inserted = await conn.fetchval(
            """
            INSERT INTO sensor_readings
                (lot_id, spot_id, event_id, sequence, occupied, observed_at, outcome)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (lot_id, event_id) DO NOTHING RETURNING true
            """,
            event.lot_id, event.spot_id, event.event_id, event.sequence, event.occupied,
            event.observed_at, "applied" if is_newer else "stale",
        )
        if inserted and is_newer:
            await conn.execute(
                """
                UPDATE spots SET occupied = $3, last_sensor_sequence = $4, last_observed_at = $5
                WHERE lot_id = $1 AND id = $2
                """,
                event.lot_id, event.spot_id, event.occupied, event.sequence, event.observed_at,
            )
            await add_event(conn, "sensor.applied", event.lot_id, event.spot_id, {
                "sensor_event_id": str(event.event_id), "sequence": event.sequence,
                "occupied": event.occupied, "observed_at": event.observed_at.isoformat(),
            })


async def record_activity(db: asyncpg.Pool, event: ActivityEvent):
    # A single statement commits before the broker message is acknowledged.
    async with db.acquire(timeout=3) as conn:
        await conn.execute(
            """
            INSERT INTO activity (event_id, kind, lot_id, spot_id, occurred_at, payload)
            VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (event_id) DO NOTHING
            """,
            event.event_id, event.type, event.lot_id, event.spot_id, event.occurred_at,
            json.dumps(event.data),
        )
