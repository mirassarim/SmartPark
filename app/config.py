import logging
import os

import asyncpg


PRIMARY_DSN = os.getenv("DATABASE_URL", "postgresql://smartpark@127.0.0.1:5432/smartpark")
REPLICA_DSN = os.getenv("REPLICA_URL", "postgresql://smartpark@127.0.0.1:5433/smartpark")
NATS_SERVERS = os.getenv("NATS_SERVERS", "nats://127.0.0.1:4222").split(",")
STREAM = "SMARTPARK"
RAW = "parking.sensor.v1"
LIFECYCLE = "parking.activity.v1"


async def pool(dsn: str, size: int = 12):
    return await asyncpg.create_pool(
        dsn, min_size=1, max_size=size, timeout=4, command_timeout=5,
        server_settings={"timezone": "UTC", "lock_timeout": "3000", "application_name": "smartpark"},
    )


def setup_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
