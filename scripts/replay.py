"""Inject a second broker copy of the same logical event and a malformed event."""
import asyncio
import json

from app.broker import Broker, publish
from app.config import LIFECYCLE, PRIMARY_DSN, RAW, STREAM, pool
from app.models import ActivityEvent, SensorEvent

from .client import activity_for, eventually, expect, reading, request, spot


def inspect_state(event_id, activity_id, lot_id, spot_id):
    history = expect(200, request(f"/api/lots/{lot_id}/spots/{spot_id}/readings"))
    assert sum(row["event_id"] == event_id for row in history) == 1
    log = activity_for(lot_id, "sensor_event_id", event_id, "sensor.applied")
    assert len(log) == 1 and log[0]["event_id"] == activity_id


async def wait_ack(js, durable, stream_sequence):
    async with asyncio.timeout(35):
        while True:
            info = await js.consumer_info(STREAM, durable)
            if info.ack_floor.stream_seq >= stream_sequence:
                return
            await asyncio.sleep(0.2)


async def main():
    lot_id, spot_id = 2, 9
    initial = spot(lot_id, spot_id)
    assert initial["state"] == "available", "Use the dedicated, free replay-test spot."
    event = SensorEvent(
        version=1, type="sensor.reading",
        **reading(lot_id, spot_id, initial["last_sensor_sequence"] + 1, False),
    )
    broker = Broker()
    database = await pool(PRIMARY_DSN, 2)
    try:
        js = await broker.jetstream()
        data = event.model_dump_json().encode()
        first = await publish(js, RAW, data, f"sensor:{lot_id}:{event.event_id}")
        await wait_ack(js, "sensor_state", first.seq)

        duplicate = await js.publish(RAW, data)  # Omit the header to exercise PostgreSQL deduplication.
        assert duplicate.seq > first.seq and not duplicate.duplicate
        await wait_ack(js, "sensor_state", duplicate.seq)

        activity = await asyncio.to_thread(
            eventually, "sensor activity", lambda: activity_for(
                lot_id, "sensor_event_id", str(event.event_id), "sensor.applied"
            )
        )
        row = activity[0]
        copy = ActivityEvent(
            version=1, type=row["kind"], event_id=row["event_id"], lot_id=lot_id,
            spot_id=spot_id, occurred_at=row["occurred_at"], data=row["payload"],
        )
        rerun = await js.publish(LIFECYCLE, copy.model_dump_json().encode())
        await wait_ack(js, "activity_log", rerun.seq)
        await asyncio.to_thread(inspect_state, str(event.event_id), row["event_id"], lot_id, spot_id)
        print("PASS: distinct stream messages share one sensor record and one activity record")

        rejected = await js.publish(RAW, json.dumps({"version": 2}).encode())
        await wait_ack(js, "sensor_state", rejected.seq)
        reason = await database.fetchval(
            "SELECT reason FROM rejected_messages WHERE stream_sequence = $1", rejected.seq
        )
        assert reason
        print("PASS: malformed event persisted in rejected_messages and acknowledged")
    finally:
        await database.close()
        await broker.close()


if __name__ == "__main__":
    asyncio.run(main())
