import json
import os
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


BASE = os.getenv("SMARTPARK_URL", "http://127.0.0.1:8000").rstrip("/")


def request(path, method="GET", body=None, headers=None, base=BASE):
    data = None if body is None else json.dumps(body).encode()
    headers = {**(headers or {}), "Content-Type": "application/json"}
    req = Request(base + path, method=method, data=data, headers=headers)
    try:
        with urlopen(req, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


def expect(code, response):
    status, body = response
    if status != code:
        raise AssertionError(f"Expected HTTP {code}, received {status}: {body}")
    return body


def eventually(description, probe, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = probe()
            if value:
                return value
        except OSError:
            pass
        time.sleep(0.2)
    raise AssertionError(f"Timed out waiting for {description}")


def spot(lot_id, spot_id, source="primary"):
    status, body = request(f"/api/lots/{lot_id}/spots?source={source}")
    if status == 503:
        return None
    expect(200, (status, body))
    result = next(item for item in body["spots"] if item["id"] == spot_id)
    return {**result, "is_replica": body["is_replica"]}


def reserve(lot_id, spot_id, key=None, seconds=120):
    return request(
        f"/api/lots/{lot_id}/spots/{spot_id}/reservations", "POST", {"hold_seconds": seconds},
        {"Idempotency-Key": str(key or uuid4())},
    )


def cancel(lot_id, reservation_id):
    return request(f"/api/lots/{lot_id}/reservations/{reservation_id}", "DELETE")


def reading(lot_id, spot_id, sequence, occupied):
    return {
        "lot_id": lot_id, "spot_id": spot_id, "event_id": str(uuid4()), "sequence": sequence,
        "occupied": occupied, "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def send_reading(data):
    return request("/api/sensors/readings", "POST", data)


def activity_for(lot_id, key, value, kind):
    events = expect(200, request(f"/api/lots/{lot_id}/activity?limit=200"))
    return [item for item in events if item["kind"] == kind and item["payload"].get(key) == value]
