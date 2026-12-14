"""Explicitly enabled index worker: python -m app.workers.interview_indexes."""
import asyncio
from sqlalchemy.exc import OperationalError
from app.config import get_settings
from app.services import interview_index as indexes
from app.services.sqlite_errors import is_sqlite_busy


async def main():
    if not indexes.configured(get_settings()):
        raise SystemExit('Interview indexing requires explicit flags, embedding model and dimensions')
    while True:
        settings = get_settings()
        try:
            work = await indexes.claim(settings)
            if work:
                await indexes.build_index(work, settings)
        except OperationalError as exc:
            if not is_sqlite_busy(exc):
                raise
        await asyncio.sleep(1)


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
