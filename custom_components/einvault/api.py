"""Communicate with the EinVault Bearer-token API."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from time import monotonic
from typing import Any

from aiohttp import (
    ClientError,
    ClientOSError,
    ClientRequest,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    ServerDisconnectedError,
)

type JsonRecord = dict[str, Any]

PAGE_SIZE = 200
MAX_OFFSET = 100_000
TIMEOUT = ClientTimeout(total=10)
RATE_WINDOW = 60
_CAPABILITY_TTL = 300
# EinVault defaults to 30 requests per minute and IP. Leave room for setup.
REQUESTS_PER_WINDOW = 28


class EinVaultApiError(Exception):
    """Report a safe description of an API failure."""

    def __init__(
        self, message: str, status: int | None = None, code: str | None = None
    ) -> None:
        """Store the HTTP status and API code when available."""
        super().__init__(message)
        self.status = status
        self.code = code


async def _no_delete_retry(
    request: ClientRequest,
    handler: Callable[[ClientRequest], Awaitable[ClientResponse]],
) -> ClientResponse:
    """Report a lost DELETE response before aiohttp's connection retry."""
    try:
        return await handler(request)
    except ClientOSError, ServerDisconnectedError:
        raise EinVaultApiError("EinVault deletion could not be confirmed") from None


class EinVaultClient:
    """Use the shared Home Assistant session for API requests."""

    def __init__(self, session: ClientSession, url: str, token: str) -> None:
        """Initialize the API client."""
        self._session = session
        self._url = url
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        self._request_times: deque[float] = deque(maxlen=REQUESTS_PER_WINDOW)
        self._rate_lock = asyncio.Lock()
        self._correction_operations: tuple[float, frozenset[str]] | None = None

    async def _async_request(
        self,
        method: str,
        endpoint: str,
        expected_status: int,
        *,
        params: dict[str, str | int] | None = None,
        body: JsonRecord | None = None,
        idempotency_key: str | None = None,
        return_response: bool = False,
    ) -> JsonRecord:
        async with self._rate_lock:
            if len(self._request_times) == REQUESTS_PER_WINDOW:
                delay = self._request_times[0] + RATE_WINDOW - monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
            self._request_times.append(monotonic())

        headers = self._headers.copy()
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key

        try:
            async with self._session.request(
                method,
                f"{self._url}/api/{endpoint}",
                headers=headers,
                params=params,
                json=body,
                timeout=TIMEOUT,
                allow_redirects=False,
                **({"middlewares": (_no_delete_retry,)} if method == "DELETE" else {}),
            ) as response:
                if response.status != expected_status:
                    code = None
                    with suppress(
                        ClientError, TimeoutError, ValueError, AttributeError
                    ):
                        code = (await response.json()).get("code")
                    raise EinVaultApiError(
                        f"HTTP {response.status} from EinVault {endpoint}",
                        response.status,
                        code if isinstance(code, str) else None,
                    )
                if expected_status == 204 or (method == "POST" and not return_response):
                    return {}
                payload = await response.json()
        except ClientError, TimeoutError, ValueError:
            raise EinVaultApiError(f"Could not reach EinVault {endpoint}") from None

        if not isinstance(payload, dict):
            raise EinVaultApiError(f"Invalid response from EinVault {endpoint}")
        return payload

    async def _async_get(self, endpoint: str, **params: str | int) -> JsonRecord:
        return await self._async_request("GET", endpoint, 200, params=params)

    async def async_correction_operations(self) -> frozenset[str]:
        """Discover the correction methods advertised by this instance."""
        cached = self._correction_operations
        if cached is not None and monotonic() < cached[0]:
            return cached[1]
        try:
            paths = (await self._async_get("openapi.json")).get("paths")
        except EinVaultApiError as err:
            if err.status != 404:
                raise
            paths = {}
        if not isinstance(paths, dict):
            raise EinVaultApiError("Invalid EinVault OpenAPI paths")
        supported = frozenset(
            action
            for action, path, method in (
                ("update_activity", "/api/logs/{id}", "patch"),
                ("delete_activity", "/api/logs/{id}", "delete"),
                ("delete_weight", "/api/weight/{id}", "delete"),
            )
            if isinstance(paths.get(path), dict) and method in paths[path]
        )
        self._correction_operations = (monotonic() + _CAPABILITY_TTL, supported)
        return supported

    async def async_correct_record(
        self, endpoint: str, body: JsonRecord | None
    ) -> None:
        """Apply one correction without resending the request on failure."""
        if body is None:
            await self._async_request("DELETE", endpoint, 204)
        else:
            await self._async_request("PATCH", endpoint, 200, body=body)

    async def async_post(
        self,
        endpoint: str,
        body: JsonRecord | None,
        idempotency_key: str,
        *,
        expected_status: int = 201,
        return_response: bool = False,
    ) -> JsonRecord:
        """Perform one write attempt. Never automatically repeat a POST."""
        return await self._async_request(
            "POST",
            endpoint,
            expected_status,
            body=body,
            idempotency_key=idempotency_key,
            return_response=return_response,
        )

    @staticmethod
    def _records(payload: JsonRecord, key: str) -> list[JsonRecord]:
        rows = payload.get(key)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise EinVaultApiError(f"Invalid EinVault {key} list")
        return rows

    async def async_get_list(
        self, endpoint: str, key: str, **params: str | int
    ) -> list[JsonRecord]:
        """Fetch an unpaginated list or a single page."""
        return self._records(await self._async_get(endpoint, **params), key)

    async def async_get_object(self, endpoint: str, **params: str | int) -> JsonRecord:
        """Read a single object from a documented endpoint."""
        return await self._async_get(endpoint, **params)

    async def async_get_page(
        self,
        endpoint: str,
        key: str,
        offset: int,
        *,
        limit: int | None = None,
        **params: str | int,
    ) -> tuple[list[JsonRecord], bool]:
        """Read and validate a page of a documented collection."""
        payload = await self._async_get(
            endpoint,
            limit=PAGE_SIZE if limit is None else limit,
            offset=offset,
            **params,
        )
        rows = self._records(payload, key)
        if payload.get("hasMore") is False:
            return rows, False
        if payload.get("hasMore") is True and rows:
            return rows, True
        raise EinVaultApiError(f"Incomplete EinVault {key} pagination")

    async def async_iter_records(
        self, endpoint: str, key: str, *, page_delay: float = 0, **params: str | int
    ) -> AsyncIterator[JsonRecord]:
        """Read more pages only as long as the caller consumes rows."""
        offset = 0
        while offset <= MAX_OFFSET:
            rows, has_more = await self.async_get_page(endpoint, key, offset, **params)
            for row in rows:
                yield row

            if not has_more:
                return
            offset += len(rows)
            if page_delay and offset <= MAX_OFFSET:
                await asyncio.sleep(page_delay)

        raise EinVaultApiError(f"Incomplete EinVault {key} pagination")
