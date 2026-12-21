"""Хранилище истории, памяти и аудита (server/09): MemoryStore (RAM) или PgStore (PostgreSQL)."""

from .base import (MEMORY_CATEGORIES, MemoryItem, Message, PurgeResult, Store, StoreError,
                   ToolCallRecord)
from .memory import MemoryStore


def build_store(dsn: str) -> Store:
    """Пустой DSN — хранилище в памяти (перезапуск стирает), иначе PostgreSQL."""
    if not dsn:
        return MemoryStore()
    from .pg import PgStore
    return PgStore(dsn)


__all__ = ["MEMORY_CATEGORIES", "MemoryItem", "MemoryStore", "Message", "PurgeResult", "Store",
           "StoreError", "ToolCallRecord", "build_store"]
