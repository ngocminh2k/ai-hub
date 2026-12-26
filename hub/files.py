"""Big files for jobs: NATS JetStream Object Store bucket AIFILES (chunked, objects expire after 24 h).
Job payloads carry only the returned key; the receiver calls get() then delete()."""
import secrets
from pathlib import Path
from nats.js.api import ObjectStoreConfig

BUCKET = "AIFILES"


async def _os(nc):
    # create is idempotent when the config is identical
    return await nc.jetstream().create_object_store(BUCKET, config=ObjectStoreConfig(ttl=86400))


async def put(nc, path):
    """Upload a file in chunks; returns the key (random + original extension)."""
    p = Path(path)
    key = secrets.token_hex(12) + p.suffix.lower()
    with open(p, "rb") as f:
        await (await _os(nc)).put(key, f)
    return key


async def get(nc, key):
    return (await (await _os(nc)).get(key)).data


async def delete(nc, key):
    try:
        await (await _os(nc)).delete(key)
    except Exception:  # already gone / expired
        pass
