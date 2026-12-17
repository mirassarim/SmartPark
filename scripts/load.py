"""Contention benchmark using one available spot."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from time import perf_counter

from .client import cancel, expect, reserve, spot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=32)
    parser.add_argument("--lot", type=int, default=2)
    parser.add_argument("--spot", type=int, default=11)
    args = parser.parse_args()
    if not 1 <= args.concurrency <= min(args.requests, 128):
        parser.error("Use 1 <= concurrency <= min(requests, 128)")
    assert spot(args.lot, args.spot)["state"] == "available", "Use a free parking spot."

    def make_request(_index):
        start = perf_counter()
        status, body = reserve(args.lot, args.spot, seconds=900)
        return status, body, (perf_counter() - start) * 1000

    start = perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as workers:
        results = list(workers.map(make_request, range(args.requests)))
    elapsed = perf_counter() - start
    counts = Counter(status for status, _, _ in results)
    timings = sorted(ms for _, _, ms in results)
    p50 = timings[ceil(len(timings) * .50) - 1]
    p95 = timings[ceil(len(timings) * .95) - 1]
    print(f"requests={args.requests} concurrency={args.concurrency} status={dict(sorted(counts.items()))}")
    print(f"elapsed={elapsed:.3f}s throughput={args.requests / elapsed:.1f} req/s "
          f"p50={p50:.1f}ms p95={p95:.1f}ms")
    winners = [body for status, body, _ in results if status == 201]
    for winner in winners:
        expect(200, cancel(args.lot, winner["id"]))
    expected = Counter({201: 1, 409: args.requests - 1})
    assert counts == expected, f"Expected {expected}; received {counts}"
    print("PASS: exactly one winner under contention")


if __name__ == "__main__":
    main()
