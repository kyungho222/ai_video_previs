"""Bind OpenAI billing to a verified request or persisted job account."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from fastapi import HTTPException

from .whoami import (
    AccountRoutingError,
    get_openai_api_key_for_db,
    normalize_openai_db_name,
)


@dataclass
class _AccountContext:
    db_name: str | None
    key: str | None = field(default=None, repr=False)
    error: str | None = field(default=None, repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


class _OpenAIAccountScope:
    def __init__(self):
        self._context = ContextVar("openai_account_context", default=None)

    @asynccontextmanager
    async def scope(self, db_name):
        token = self._context.set(_AccountContext(normalize_openai_db_name(db_name)))
        try:
            yield
        finally:
            self._context.reset(token)

    @property
    def account_db_name(self):
        context = self._context.get()
        return context.db_name if context is not None else None

    @property
    def has_account(self):
        return self.account_db_name is not None

    async def resolve_openai_key(self, default_key=None):
        context = self._context.get()
        if context is None or context.db_name is None:
            return default_key
        async with context.lock:
            if context.error is not None:
                raise AccountRoutingError(context.error)
            if context.key is None:
                try:
                    context.key = await asyncio.to_thread(get_openai_api_key_for_db, context.db_name)
                except AccountRoutingError as error:
                    context.error = str(error)
                    raise
            return context.key


openai_accounts = _OpenAIAccountScope()
ACCOUNT_DB_FIELD = "openaiAccountDbName"


def request_account_db(request, body, config):
    db_name = getattr(request.state, "tenant_db_name", None)
    if (
        db_name is None
        and config.get("PREVIS_STORAGE_MODE") == "local-files"
        and request.client is not None
        and request.client.host in {"127.0.0.1", "::1"}
        and request.url.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        db_name = body.get("db_name")
    if db_name is None and config.get("PREVIS_STORAGE_MODE") == "server":
        supplied = body.get("db_name")
        allowed = (config.get("PREVIS_OPENAI_CONSOLE_DB_NAMES") or "").split(",")
        if isinstance(supplied, str) and supplied.strip() in {name.strip() for name in allowed if name.strip()}:
            db_name = supplied
    try:
        return normalize_openai_db_name(db_name)
    except AccountRoutingError as error:
        raise HTTPException(422, detail=str(error)) from None


def openai_routing_options():
    if openai_accounts.has_account:
        return {"openai_key_resolver": openai_accounts.resolve_openai_key}
    return {}
