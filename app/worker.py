import asyncio
import json
import logging
import sys

import asyncpg
import nats
from pydantic import ValidationError

from .broker import Broker, configure, publish
from .config import LIFECYCLE, PRIMARY_DSN, RAW, STREAM, pool, setup_logging
from .models import ActivityEvent, SensorEvent
from .repository import NotFound, apply_sensor, record_activity, sweep_expired


logger = logging.getLogger(__name__)


async def relay_one(db, broker):
    async with db.acquire(timeout=3) as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT * FROM outbox WHERE published_at IS NULL
            ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
            """
        )
        if row is None:
            return False
        event = ActivityEvent(
            version=1, type=row["kind"], event_id=row["id"], lot_id=row["lot_id"],
            spot_id=row["spot_id"], occurred_at=row["created_at"], data=json.loads(row["payload"]),
        )
        js = await broker.jetstream()
        await publish(js, LIFECYCLE, event.model_dump_json().encode(), f"activity:{event.event_id}")
        await conn.execute("UPDATE outbox SET published_at = clock_timestamp() WHERE id = $1", row["id"])
        return True


async def relay(db, broker):
    while True:
        try:
            if not await relay_one(db, broker):
                await asyncio.sleep(0.1)
        except (nats.errors.Error, asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
            logger.warning("Outbox publish delayed: %s", exc)
            await asyncio.sleep(0.5)


async def expire(db):
    while True:
        try:
            await sweep_expired(db)
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
            logger.warning("Expiry scan delayed: %s", exc)
        await asyncio.sleep(1)


async def quarantine(db, msg, durable, exc):
    async with db.acquire(timeout=3) as conn:
        await conn.execute(
            """
            INSERT INTO rejected_messages (stream_sequence, consumer, reason, payload)
            VALUES ($1, $2, $3, $4) ON CONFLICT (stream_sequence) DO NOTHING
            """,
            msg.metadata.sequence.stream, durable, str(exc)[:500], msg.data,
        )
    logger.warning("Rejected message %s in %s", msg.metadata.sequence.stream, durable)


async def process_message(db, msg, durable, model, handler):
    try:
        event = model.model_validate_json(msg.data)
        await handler(db, event)
    except (ValidationError, NotFound) as exc:
        await quarantine(db, msg, durable, exc)
    await msg.ack()


async def consume(db, broker, durable, subject, model, handler):
    while True:
        try:
            js = await broker.jetstream()
            subscriber = await js.pull_subscribe(subject, durable, stream=STREAM)
            try:
                while True:
                    try:
                        messages = await subscriber.fetch(batch=16, timeout=1)
                    except nats.errors.TimeoutError:
                        continue
                    for msg in messages:
                        try:
                            await process_message(db, msg, durable, model, handler)
                        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
                            logger.warning("Message processing delayed: %s", exc)
                            await msg.nak(delay=2)
            finally:
                await subscriber.unsubscribe()
        except (nats.errors.Error, OSError, TimeoutError) as exc:
            logger.warning("Consumer %s reconnecting: %s", durable, exc)
            await asyncio.sleep(0.5)


async def run(role):
    if role == "bootstrap":
        for attempt in range(60):
            try:
                await configure()
                return
            except (nats.errors.Error, OSError, TimeoutError) as exc:
                logger.warning("Waiting for JetStream quorum: %s", exc)
                if attempt == 59:
                    raise
                await asyncio.sleep(1)
    db = await pool(PRIMARY_DSN, 8)
    broker = Broker()
    try:
        if role == "relay":
            await relay(db, broker)
        elif role == "expiry":
            await expire(db)
        elif role == "sensor":
            await consume(db, broker, "sensor_state", RAW, SensorEvent, apply_sensor)
        else:
            await consume(db, broker, "activity_log", LIFECYCLE, ActivityEvent, record_activity)
    finally:
        await broker.close()
        await db.close()


if __name__ == "__main__":
    setup_logging()
    if len(sys.argv) != 2 or sys.argv[1] not in {"bootstrap", "relay", "expiry", "sensor", "activity"}:
        raise SystemExit("Usage: python -m app.worker {bootstrap|relay|expiry|sensor|activity}")
    asyncio.run(run(sys.argv[1]))
