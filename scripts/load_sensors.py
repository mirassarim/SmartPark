"""Publish in parallel across eight places and verify eventual persistence."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from time import perf_counter

from .client import eventually, expect, reading, request, send_reading, spot


LOT = 2
PLACES = range(1, 9)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-spot", type=int, default=50)
    parser.add_argument("--concurrency", type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.per_spot <= 180 or not 1 <= args.concurrency <= 128:
        parser.error("Use 1..180 readings per spot and 1..128 threads.")

    payloads = []
    expected_ids = {}
    final_sequences = {}
    for spot_id in PLACES:
        current = spot(LOT, spot_id)
        assert current["state"] == "available", "Use free test spots 1–8 in lot 2."
        initial = current["last_sensor_sequence"]
        final_sequences[spot_id] = initial + args.per_spot
        messages = [
            reading(LOT, spot_id, initial + offset, offset < args.per_spot and offset % 2 == 1)
            for offset in range(1, args.per_spot + 1)
        ]
        expected_ids[spot_id] = {event["event_id"] for event in messages}
        # Publish the highest sequence first within each group to exercise stale readings.
        payloads.append(list(reversed(messages)))
    payloads = [event for round_of_events in zip(*payloads) for event in round_of_events]

    def send(event):
        started = perf_counter()
        result = send_reading(event)
        return result[0], (perf_counter() - started) * 1000

    started = perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        results = list(executor.map(send, payloads))
    elapsed = perf_counter() - started
    statuses = Counter(status for status, _ in results)
    timings = sorted(ms for _, ms in results)
    print(f"requests={len(payloads)} concurrency={args.concurrency} status={dict(sorted(statuses.items()))}")
    print(f"publish_elapsed={elapsed:.3f}s throughput={len(payloads) / elapsed:.1f} req/s "
          f"p95={timings[ceil(len(timings) * .95) - 1]:.1f}ms")
    assert statuses == {202: len(payloads)}, statuses

    def persisted():
        outcomes = Counter()
        for spot_id in PLACES:
            rows = expect(200, request(f"/api/lots/{LOT}/spots/{spot_id}/readings?limit=200"))
            latest = [row for row in rows if row["event_id"] in expected_ids[spot_id]]
            if len(latest) != args.per_spot:
                return None
            outcomes.update(row["outcome"] for row in latest)
        return outcomes

    outcomes = eventually("all accepted sensor readings in PostgreSQL", persisted, timeout=60)
    for spot_id, sequence in final_sequences.items():
        current = spot(LOT, spot_id)
        assert current["last_sensor_sequence"] == sequence and not current["occupied"], current
    print(f"PASS: persisted={dict(sorted(outcomes.items()))}, "
          f"end_to_end={perf_counter() - started:.3f}s, all final states match highest sequence")


if __name__ == "__main__":
    main()
