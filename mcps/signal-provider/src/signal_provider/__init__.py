import argparse
import asyncio


async def _run(transport: str) -> None:
    from mcp.server.transport_security import TransportSecuritySettings

    from .server import create_server

    async with create_server() as server:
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
