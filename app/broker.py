import asyncio
import logging

import nats
from nats.js.api import ConsumerConfig, RetentionPolicy, StorageType, StreamConfig

from .config import LIFECYCLE, NATS_SERVERS, RAW, STREAM


logger = logging.getLogger(__name__)


async def connection_error(exc):
    logger.warning("NATS connection: %s", exc)


class Broker:
    def __init__(self):
        self.client = None
        self.lock = asyncio.Lock()

    async def jetstream(self):
        async with self.lock:
            if self.client is None or self.client.is_closed:
                client = nats.NATS()
                try:
                    async with asyncio.timeout(3):
                        await client.connect(
                            NATS_SERVERS, connect_timeout=1, max_reconnect_attempts=-1,
                            reconnect_time_wait=0.3, ping_interval=5, error_cb=connection_error,
                        )
                except (Exception, asyncio.CancelledError):
                    await client.close()
                    raise
                self.client = client
        return self.client.jetstream(timeout=2)

    async def close(self):
        if self.client is not None:
            await self.client.close()


async def configure():
    broker = Broker()
    try:
        js = await broker.jetstream()
        await js.add_stream(config=StreamConfig(
            name=STREAM, subjects=[RAW, LIFECYCLE], num_replicas=3, storage=StorageType.FILE,
            retention=RetentionPolicy.LIMITS, duplicate_window=120,
        ))
        for durable, subject in (("sensor_state", RAW), ("activity_log", LIFECYCLE)):
            await js.add_consumer(STREAM, ConsumerConfig(
                durable_name=durable, filter_subject=subject, ack_wait=30,
                num_replicas=3, max_ack_pending=256,
            ))
    finally:
        await broker.close()


async def publish(js, subject, encoded, message_id):
    return await js.publish(subject, encoded, headers={"Nats-Msg-Id": message_id}, timeout=2)
