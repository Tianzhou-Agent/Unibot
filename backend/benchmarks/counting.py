"""Exact counts of the storage work a measured turn causes: logical repository calls, SQL statements, Redis operations.

Counting is armed per measured coroutine with a context variable, not globally: the app's background loops (the
schedule poller, the document edit worker, run recovery) run in their own contexts and are never counted, while
everything a request causes (including tasks it starts and in-process MCP servers it calls) is.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import re
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from tianzhou_agent_platform.store.database.mysql import MySqlStore
from tianzhou_agent_platform.store.lifecycle import StorageStores
from tianzhou_agent_platform.store.memory_repository import InMemoryRepository
from tianzhou_agent_platform.store.models import CacheEntry, DeleteResult, WriteResult
from tianzhou_agent_platform.store.nas.filesystem import NasStore
from tianzhou_agent_platform.store.repository import PersistentRepository, repository_tables
from tianzhou_agent_platform.store.schema import ensure_schema


@dataclass
class Measurement:
    repository: Counter[str] = field(default_factory=Counter)
    sql: Counter[str] = field(default_factory=Counter)
    sql_tables: Counter[str] = field(default_factory=Counter)
    redis: Counter[str] = field(default_factory=Counter)
    elapsed_ms: float = 0.0

    def add(self, other: Measurement) -> None:
        self.repository.update(other.repository)
        self.sql.update(other.sql)
        self.sql_tables.update(other.sql_tables)
        self.redis.update(other.redis)

    def summary(self, *, sql: bool) -> dict[str, Any]:
        result: dict[str, Any] = {
            "repository_calls": sum(self.repository.values()),
            "repository_calls_by_method": dict(sorted(self.repository.items())),
        }
        if sql:
            result.update(
                sql_statements=sum(self.sql.values()),
                sql_statements_by_verb=dict(sorted(self.sql.items())),
                sql_statements_by_table=dict(sorted(self.sql_tables.items())),
                redis_operations=dict(sorted(self.redis.items())),
            )
        return result


_active: ContextVar[Measurement | None] = ContextVar("benchmark_measurement", default=None)
# Repository methods calling each other count once: only the outermost call is a logical call by the host.
_depth: ContextVar[int] = ContextVar("benchmark_repository_depth", default=0)


@contextmanager
def measuring() -> Iterator[Measurement]:
    """Count what the code run inside the block causes. A nested block's counts are also added to the outer one."""
    measurement = Measurement()
    parent = _active.get()
    token = _active.set(measurement)
    start = perf_counter()
    try:
        yield measurement
    finally:
        measurement.elapsed_ms = (perf_counter() - start) * 1000
        _active.reset(token)
        if parent is not None:
            parent.add(measurement)


def _counted(name: str, method: Any) -> Any:
    @functools.wraps(method)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        measurement = _active.get()
        depth = _depth.get()
        if measurement is not None and depth == 0:
            measurement.repository[name] += 1
        token = _depth.set(depth + 1)
        try:
            return await method(self, *args, **kwargs)
        finally:
            _depth.reset(token)

    return wrapper


def _count_public_coroutines(cls: type, base: type) -> type:
    for name in dir(base):
        method = getattr(base, name)
        if not name.startswith("_") and inspect.iscoroutinefunction(method):
            setattr(cls, name, _counted(name, method))
    return cls


class CountingRepository(InMemoryRepository):
    """The in-memory repository, counting every public coroutine method call made while a measurement is armed."""


class CountingPersistentRepository(PersistentRepository):
    """The SQL repository, counted the same way."""


_count_public_coroutines(CountingRepository, InMemoryRepository)
_count_public_coroutines(CountingPersistentRepository, PersistentRepository)

_TABLE = re.compile(r'\b(?:FROM|INTO|UPDATE|JOIN)\s+[`"]?(\w+)', re.IGNORECASE)


class SqlStatementCounter:
    """Counts every statement the engine sends (``before_cursor_execute``) to the measurement armed at the time."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        event.listen(engine.sync_engine, "before_cursor_execute", self._before)

    def _before(self, _conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        measurement = _active.get()
        if measurement is None:
            return
        measurement.sql[statement.lstrip().split(None, 1)[0].upper()] += 1
        table = _TABLE.search(statement)
        measurement.sql_tables[table.group(1) if table else "-"] += 1


class LocalRedisStore:
    """In-process stand-in for ``RedisStore`` (run leases, locks, pub/sub) for a single-process SQL benchmark.

    Values never expire: a benchmark run is shorter than any TTL the host sets.
    """

    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._subscribers: dict[str, list[asyncio.Queue[Any]]] = {}

    @staticmethod
    def _key(namespace: str, key: str) -> str:
        return f"{namespace}:{key}"

    @staticmethod
    def _count(operation: str) -> None:
        measurement = _active.get()
        if measurement is not None:
            measurement.redis[operation] += 1

    async def get(self, namespace: str, key: str) -> CacheEntry | None:
        self._count("get")
        raw = self._values.get(self._key(namespace, key))
        return None if raw is None else CacheEntry(namespace=namespace, key=key, value=json.loads(raw))

    async def set(self, namespace: str, key: str, value: Any, ttl_seconds: int | None = None) -> WriteResult:
        self._count("set")
        self._values[self._key(namespace, key)] = json.dumps(value, default=str)
        return WriteResult(written=True)

    async def set_if_absent(self, namespace: str, key: str, value: Any, ttl_seconds: int | None = None) -> WriteResult:
        self._count("set_if_absent")
        if self._key(namespace, key) in self._values:
            return WriteResult(written=False)
        self._values[self._key(namespace, key)] = json.dumps(value, default=str)
        return WriteResult(written=True)

    async def set_max_int(self, namespace: str, key: str, value: int, ttl_seconds: int | None = None) -> WriteResult:
        self._count("set_max_int")
        current = self._values.get(self._key(namespace, key))
        if current is not None and int(json.loads(current)) >= value:
            return WriteResult(written=False)
        self._values[self._key(namespace, key)] = json.dumps(value)
        return WriteResult(written=True)

    async def refresh_if_value(self, namespace: str, key: str, value: Any, *, ttl_seconds: int) -> WriteResult:
        self._count("refresh_if_value")
        return WriteResult(written=self._values.get(self._key(namespace, key)) == json.dumps(value, default=str))

    async def delete_if_value(self, namespace: str, key: str, value: Any) -> DeleteResult:
        self._count("delete_if_value")
        if self._values.get(self._key(namespace, key)) != json.dumps(value, default=str):
            return DeleteResult(deleted=False)
        del self._values[self._key(namespace, key)]
        return DeleteResult(deleted=True)

    async def delete(self, namespace: str, key: str) -> DeleteResult:
        self._count("delete")
        return DeleteResult(deleted=self._values.pop(self._key(namespace, key), None) is not None)

    async def exists(self, namespace: str, key: str) -> bool:
        self._count("exists")
        return self._key(namespace, key) in self._values

    async def expire(self, namespace: str, key: str, ttl_seconds: int) -> WriteResult:
        self._count("expire")
        return WriteResult(written=self._key(namespace, key) in self._values)

    async def publish(self, namespace: str, key: str, value: Any) -> int:
        self._count("publish")
        queues = self._subscribers.get(self._key(namespace, key), [])
        for queue in queues:
            queue.put_nowait(value)
        return len(queues)

    @asynccontextmanager
    async def subscribe(self, namespace: str, key: str) -> AsyncIterator[AsyncIterator[Any]]:
        self._count("subscribe")
        queue: asyncio.Queue[Any] = asyncio.Queue()
        channel = self._subscribers.setdefault(self._key(namespace, key), [])
        channel.append(queue)

        async def messages() -> AsyncIterator[Any]:
            while True:
                yield await queue.get()

        try:
            yield messages()
        finally:
            channel.remove(queue)

    @asynccontextmanager
    async def lease(
        self, namespace: str, key: str, *, ttl_seconds: int, blocking_timeout_seconds: float | None = None
    ) -> AsyncIterator[bool]:
        self._count("lease")
        lock = self._locks.setdefault(self._key(namespace, key), asyncio.Lock())
        if blocking_timeout_seconds is None:
            if lock.locked():
                yield False
                return
            await lock.acquire()
        else:
            try:
                await asyncio.wait_for(lock.acquire(), blocking_timeout_seconds)
            except TimeoutError:
                yield False
                return
        try:
            yield True
        finally:
            lock.release()

    async def close(self) -> None:
        return None


async def sqlite_repository(root: Path) -> tuple[CountingPersistentRepository, SqlStatementCounter]:
    """A fresh ``PersistentRepository`` on a disposable SQLite file, with the application's own schema."""
    root.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{(root / 'unibot.db').as_posix()}")
    await ensure_schema(engine)
    counter = SqlStatementCounter(engine)
    mysql = MySqlStore(engine, async_sessionmaker(engine, expire_on_commit=False), resource_tables=repository_tables)
    stores = StorageStores(mysql=mysql, redis=LocalRedisStore(), nas=NasStore(root / "nas"))  # type: ignore[arg-type]
    repository = CountingPersistentRepository(stores)
    await repository.initialize()
    return repository, counter
