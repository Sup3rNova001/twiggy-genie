"""Usage: uv run python -m scripts.seed [--force]"""

import asyncio
import json
import sys

from app.core.db import SessionLocal, create_all
from app.services.seed import seed


async def main() -> None:
    await create_all()
    async with SessionLocal() as session:
        result = await seed(session, force="--force" in sys.argv)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
