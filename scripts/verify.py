"""Repeatable black-box assertions using lot 2, spot 12."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from .client import activity_for, cancel, eventually, expect, reading, request, reserve, send_reading, spot


LOT = 2
SPOT = 12


def assert_clean():
    current = spot(LOT, SPOT)
    assert current and not current["reservation_id"], "Cancel the existing demo reservation first."
    if current["occupied"]:
        reset = reading(LOT, SPOT, current["last_sensor_sequence"] + 1, False)
        expect(202, send_reading(reset))
        eventually("spot becomes free", lambda: spot(LOT, SPOT)["state"] == "available")
    return spot(LOT, SPOT)


def main():
    start = assert_clean()
    path = f"/api/lots/{LOT}/spots/{SPOT}/readings?limit=200"
    sequence = start["last_sensor_sequence"] + 1
    new = reading(LOT, SPOT, sequence + 1, True)
    old = reading(LOT, SPOT, sequence, False)
    free = reading(LOT, SPOT, sequence + 2, False)
    expect(202, send_reading(new))
    eventually("occupied spot projection", lambda: spot(LOT, SPOT)["state"] == "occupied")
    expect(409, reserve(LOT, SPOT))
    expect(202, send_reading(old))
    expect(202, send_reading(new))
    def read_history():
        rows = expect(200, request(path))
        event_ids = {row["event_id"] for row in rows}
        if {new["event_id"], old["event_id"]} <= event_ids:
            return rows

    history = eventually("both readings in history", read_history)
    assert sum(item["event_id"] == new["event_id"] for item in history) == 1
    assert next(item for item in history if item["event_id"] == old["event_id"])["outcome"] == "stale"
    assert spot(LOT, SPOT)["state"] == "occupied"
    expect(202, send_reading(free))
    eventually("free spot projection", lambda: spot(LOT, SPOT)["state"] == "available")
    print("PASS: new and stale sensor data, broker duplicate, occupied spot rejection")

    key = uuid4()
    with ThreadPoolExecutor(max_workers=16) as workers:
        retries = list(workers.map(lambda _: reserve(LOT, SPOT, key, 30), range(16)))
    assert sorted(code for code, _ in retries) == [200] * 15 + [201], retries
    assert len({result["id"] for _, result in retries}) == 1
    reservation_id = retries[0][1]["id"]
    try:
        expect(409, reserve(LOT, SPOT, key, 31))
        expect(409, reserve(LOT, SPOT))
        def replicated():
            view = spot(LOT, SPOT, "replica")
            return view and view["is_replica"] and view["reservation_id"] == reservation_id

        eventually("replica replays reservation", replicated)
        events = eventually("created event in projection", lambda: activity_for(
            LOT, "reservation_id", reservation_id, "reservation.created"
        ))
        assert len(events) == 1
    finally:
        assert expect(200, cancel(LOT, reservation_id))["status"] == "cancelled"
    assert expect(200, cancel(LOT, reservation_id))["status"] == "cancelled"
    eventually("cancelled event in projection", lambda: activity_for(
        LOT, "reservation_id", reservation_id, "reservation.cancelled"
    ))
    print("PASS: 16 concurrent retries, single reservation, DB replica, idempotent cancellation")

    expiring = expect(201, reserve(LOT, SPOT, seconds=5))
    events = eventually("expiry event", lambda: activity_for(
        LOT, "reservation_id", expiring["id"], "reservation.expired"
    ))
    assert len(events) == 1
    result = expect(200, request(f"/api/lots/{LOT}/reservations/{expiring['id']}"))
    assert not result["is_effective"] and result["status"] == "expired"
    renewed = expect(201, reserve(LOT, SPOT))
    expect(200, cancel(LOT, renewed["id"]))
    print("PASS: expired hold, expiry event, rebooking")


if __name__ == "__main__":
    main()
