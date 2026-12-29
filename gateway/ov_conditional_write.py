"""Single conditional write using the SDK installed alongside the OV CLI."""
import asyncio
import json
import sys

from openviking_sdk import AsyncHTTPClient
from openviking_sdk.errors import ConflictError


async def main():
    payload = json.load(sys.stdin)
    client = AsyncHTTPClient(timeout=24)
    try:
        await client.initialize()
        await client.batch_write(**payload)
    finally:
        await client.close()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except ConflictError:
        sys.exit(3)
    except Exception:
        # The gateway sends a fixed error without echoing content or SDK diagnostics.
        sys.exit(1)
