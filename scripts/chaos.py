"""Stop and restart JetStream nodes in the local demo stack."""
import subprocess

from .client import activity_for, cancel, eventually, expect, reading, request, reserve, send_reading, spot


LOT = 2
SPOT = 10
MONITORS = [f"http://127.0.0.1:{port}" for port in (8222, 8223, 8224)]
NODES = {"nats1", "nats2", "nats3"}


def control(action, *nodes):
    subprocess.run(["docker", "compose", action, *nodes], check=True)


def cluster():
    for node, url in zip(sorted(NODES), MONITORS):
        try:
            stats = expect(200, request("/jsz?accounts=true&streams=true&raft=true", base=url))
        except OSError:
            continue
        for account in stats.get("account_details", []):
            for stream in account.get("stream_detail", []):
                state = stream.get("cluster", {})
                if stream["name"] == "SMARTPARK" and state.get("leader") == node:
                    return state
    return {}


def ready_cluster():
    state = cluster()
    if state.get("leader") and len(state.get("replicas", [])) == 2:
        if all(replica.get("current") and not replica.get("offline") for replica in state["replicas"]):
            return state
    return None


def main():
    state = eventually("three current stream replicas", ready_cluster)
    first_leader = state["leader"]
    others = sorted(NODES - {first_leader})
    current = spot(LOT, SPOT)
    assert current["state"] == "available", "Use the dedicated, free chaos-test spot in lot 2."
    old_seq = current["last_sensor_sequence"]
    booked = None
    try:
        control("stop", first_leader)
        probe = reading(LOT, SPOT, old_seq + 1, False)
        eventually("publish acknowledged after leader failure", lambda: send_reading(probe)[0] == 202)
        eventually("reading processed", lambda: spot(LOT, SPOT)["last_sensor_sequence"] == old_seq + 1)
        state = eventually("new stream leader", lambda: (
            data if (data := cluster()).get("leader") in others else None
        ))
        print(f"PASS: stopped stream leader {first_leader}; new leader {state['leader']}; sensor write succeeded")

        control("stop", state["leader"])
        probe = reading(LOT, SPOT, old_seq + 2, False)
        eventually("sensor writes fail without majority", lambda: send_reading(probe)[0] == 503)
        booked = expect(201, reserve(LOT, SPOT))
        diagnostics = expect(200, request("/api/diagnostics"))
        assert diagnostics["pending_outbox"] > 0, diagnostics
        assert not activity_for(LOT, "reservation_id", booked["id"], "reservation.created")
        print("PASS: without quorum sensor writes return 503; SQL booking succeeds and outbox holds event")
    finally:
        control("start", *sorted(NODES))

    try:
        eventually("all replicas recover", ready_cluster)
        eventually("retried sensor event accepted", lambda: send_reading(probe)[0] == 202)
        eventually("retried event processed", lambda: spot(LOT, SPOT)["last_sensor_sequence"] == old_seq + 2)
        events = eventually("outbox replay after quorum returns", lambda: activity_for(
            LOT, "reservation_id", booked["id"], "reservation.created"
        ))
        assert len(events) == 1
        print("PASS: quorum restored, sensor retry processed, pending outbox produced one activity row")
    finally:
        if booked:
            expect(200, cancel(LOT, booked["id"]))


if __name__ == "__main__":
    main()
