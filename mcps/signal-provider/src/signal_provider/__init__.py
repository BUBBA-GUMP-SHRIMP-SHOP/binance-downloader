import argparse
import asyncio


async def _run(transport: str) -> None:
    from mcp.server.transport_security import TransportSecuritySettings

    import uvicorn
    from starlette.routing import WebSocketRoute

    from .recommendations import Recommendations
    from .server import create_server

    recommendations = Recommendations()
    async with create_server(recommendations) as server:
        if transport == "stdio":
            await server.run_stdio_async()
        else:
            app = server.streamable_http_app(
                host="0.0.0.0",
                json_response=True,
                stateless_http=True,
                transport_security=TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
                ),
            )
            app.routes.append(WebSocketRoute("/ws", recommendations.websocket))
            await uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=8000)).serve()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    asyncio.run(_run(parser.parse_args().transport))
