"""Where Genie's conversation state lives, so a chat survives a restart or a deploy.

LangGraph checkpoints the agent state after every step. Postgres is the production store, a SQLite file
serves local runs, and MemorySaver backs tests and is the fallback when the durable store is unreachable.
Opening the store never blocks or fails app boot: Genie then runs on process memory and /health says so.
"""

import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.engine import make_url

from app.agent.graph import build_graph
from app.agent.graph import graph as default_graph
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 8.0  # seconds to reach Postgres before falling back to process memory
POOL_SIZE = 4
SETUP_LOCK = 7_449_105  # pg_advisory_lock key, shared by every container booting against one database


@dataclass
class Store:
    saver: BaseCheckpointSaver
    kind: str  # postgres | sqlite | memory
    degraded: bool = False  # a durable store was configured but could not be opened


_DEFAULT = Store(default_graph.checkpointer, "memory")
_current = _DEFAULT


def current() -> Store:
    return _current


def libpq_url(database_url: str) -> str:
    """The same database as `Settings.db_url`, spelled for libpq (psycopg) instead of asyncpg."""
    parts = urlsplit(database_url)
    scheme = parts.scheme.split("+")[0]
    query = dict(parse_qsl(parts.query))
    if ssl := query.pop("ssl", None):  # asyncpg spells sslmode=require as ssl=require
        query.setdefault("sslmode", "disable" if ssl in {"disable", "false", "0"} else "require")
    return urlunsplit(
        parts._replace(scheme="postgresql" if scheme == "postgres" else scheme, query=urlencode(query))
    )


async def _open_sqlite(stack: contextlib.AsyncExitStack, path: str) -> Store:
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    conn = await aiosqlite.connect(path)
    try:
        saver = AsyncSqliteSaver(conn)
        await saver.setup()
    except BaseException:
        await conn.close()
        raise
    stack.push_async_callback(conn.close)
    return Store(saver, "sqlite")


async def _open_postgres(stack: contextlib.AsyncExitStack, database_url: str) -> Store:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    pool = AsyncConnectionPool(
        libpq_url(database_url),
        name="twiggy-checkpoints",
        min_size=1,
        max_size=POOL_SIZE,
        open=False,
        check=AsyncConnectionPool.check_connection,
        # The saver's migrations use CREATE INDEX CONCURRENTLY, which needs autocommit.
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    try:
        await pool.open(wait=True, timeout=CONNECT_TIMEOUT)
        saver = AsyncPostgresSaver(pool)
        # Containers booting together (a rolling deploy) would otherwise race the schema migration.
        async with pool.connection() as lock_conn:
            await lock_conn.execute("SELECT pg_advisory_lock(%s)", (SETUP_LOCK,))
            try:
                await saver.setup()
            finally:
                await lock_conn.execute("SELECT pg_advisory_unlock(%s)", (SETUP_LOCK,))
    except BaseException:
        await pool.close()
        raise
    stack.push_async_callback(pool.close)
    return Store(saver, "postgres")


async def _open(stack: contextlib.AsyncExitStack, settings: Settings) -> Store:
    url = make_url(settings.db_url)
    backend = url.get_backend_name()
    if settings.checkpointer == "memory" or backend not in {"postgresql", "sqlite"}:
        return Store(MemorySaver(), "memory")
    if backend == "sqlite" and url.database in {None, "", ":memory:"}:
        return Store(
            MemorySaver(), "memory"
        )  # an in-memory database cannot be shared with a second connection
    try:
        if backend == "postgresql":
            return await _open_postgres(stack, settings.database_url)
        return await _open_sqlite(stack, url.database)
    except Exception:
        logger.exception(
            "durable chat memory is unavailable; Genie will forget chats when the server restarts"
        )
        return Store(MemorySaver(), "memory", degraded=True)


@contextlib.asynccontextmanager
async def running(settings: Settings | None = None) -> AsyncIterator[Store]:
    """Open the store for the lifetime of the app and run Genie on it."""
    from app.agent import runtime

    global _current
    async with contextlib.AsyncExitStack() as stack:
        store = await _open(stack, settings or get_settings())
        _current = store
        runtime.use_graph(build_graph(store.saver))
        logger.info("genie chat memory: %s%s", store.kind, " (degraded)" if store.degraded else "")
        try:
            yield store
        finally:
            runtime.use_graph(None)
            _current = _DEFAULT


async def delete_thread(thread_key: str) -> None:
    """Forget the agent's state for one chat (`<user_id>:<thread_id>`)."""
    await _current.saver.adelete_thread(thread_key)
