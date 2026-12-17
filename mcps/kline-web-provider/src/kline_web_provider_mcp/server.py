from __future__ import annotations

import argparse
import asyncio
import os

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings


DEFAULT_BASE_URL = "http://127.0.0.1:8000"
BASE_URL_ENV_VAR = "KLINE_WEB_PROVIDER_BASE_URL"


async def _get(client: httpx.AsyncClient, path: str) -> str:
    response = await client.get(path)
    response.raise_for_status()
    return response.text


async def _post(
    client: httpx.AsyncClient,
    path: str,
    symbol: str,
    date: str,
    window: int,
    clusters: int,
    *,
    include_config_meta: bool = False,
    carry_forward: bool = False,
    gain: bool = False,
) -> str:
    params: dict[str, str] = {}
    if include_config_meta:
        params["includeConfigMeta"] = "true"
    if carry_forward:
        params["carry-forward"] = "true"
    if gain:
        params["gain"] = "true"
    response = await client.post(
        path,
        json={"symbol": symbol, "date": date, "window": window, "clusters": clusters},
        params=params,
        timeout=90.0,
    )
    response.raise_for_status()
    return response.text


def create_server(client: httpx.AsyncClient) -> MCPServer:
`    mcp = MCPServer("kline-web-provider")

    @mcp.resource("kline-web-provider://index")
    async def index() -> str:
        return await _get(client, "/")

    @mcp.resource("kline-web-provider://health")
    async def health() -> str:
        return await _get(client, "/health")

    @mcp.resource("kline-web-provider://klines/{symbol}/{date}/{window}/{clusters}")
    async def klines_csv(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:
        return await _post(client, "/klines", symbol, date, window, clusters)

    @mcp.resource("kline-web-provider://klines/meta/{symbol}/{date}/{window}/{clusters}")
    async def klines_csv_with_meta(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:
        return await _post(
            client,
            "/klines",
            symbol,
            date,
            window,
            clusters,
            include_config_meta=True,
        )

    @mcp.resource(
        "kline-web-provider://klines-jsonl/{symbol}/{date}/{window}/{clusters}/{carry_forward}/{gain}"
    )
    async def klines_jsonl(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
        carry_forward: bool,
        gain: bool,
    ) -> str:
        return await _post(
            client,
            "/klines-jsonl",
            symbol,
            date,
            window,
            clusters,
            carry_forward=carry_forward,
            gain=gain,
        )

    @mcp.resource(
        "kline-web-provider://klines-jsonl/meta/{symbol}/{date}/{window}/{clusters}/{carry_forward}/{gain}"
    )
    async def klines_jsonl_with_meta(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
        carry_forward: bool,
        gain: bool,
    ) -> str:
        return await _post(
            client,
            "/klines-jsonl",
            symbol,
            date,
            window,
            clusters,
            include_config_meta=True,
            carry_forward=carry_forward,
            gain=gain,
        )

    @mcp.resource("kline-web-provider://indi-jsonl/{symbol}/{date}/{window}/{clusters}")
    async def indi_jsonl(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:
        return await _post(client, "/indi-jsonl", symbol, date, window, clusters)

    @mcp.resource("kline-web-provider://indi-jsonl/meta/{symbol}/{date}/{window}/{clusters}")
    async def indi_jsonl_with_meta(
        symbol: str,
        date: str,
        window: int,
        clusters: int,
    ) -> str:
        return await _post(
            client,
            "/indi-jsonl",
            symbol,
            date,
            window,
            clusters,
            include_config_meta=True,
        )
`
    return mcp


async def _run(transport: str) -> None:
    base_url = os.getenv(BASE_URL_ENV_VAR, DEFAULT_BASE_URL).rstrip("/")
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        server = create_server(client)
        if transport == "stdio":
            await server.run_stdio_async()
        else:
            await server.run_streamable_http_async(
                host="0.0.0.0",
                port=8000,
                json_response=True,
                stateless_http=True,
                transport_security=TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
                ),
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    asyncio.run(_run(parser.parse_args().transport))


if __name__ == "__main__":
    main()
