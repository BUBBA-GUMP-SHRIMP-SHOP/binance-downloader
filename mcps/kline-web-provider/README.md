# kline-web-provider MCP server

This MCP server exposes CSV and JSON Lines resources backed by the
[Rust kline-web-provider service](../../projects/kline-web-provider/README.md).

## Setup

Start the HTTP backend from the repository root:

```bash
cargo run -p kline-web-provider
```

Install the MCP server in a separate terminal with Python 3.11 or later. The
package installs MCP Python SDK 2.x.

```bash
cd mcps/kline-web-provider
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

## Connect an MCP client

Configure your client to launch the following stdio subprocess. Replace the
example path with the absolute path to your virtual environment. For clients
that use an `mcpServers` JSON configuration, use:

```json
{
  "mcpServers": {
    "kline-web-provider": {
      "command": "/absolute/path/to/binance-downloader/mcps/kline-web-provider/.venv/bin/kline-web-provider-mcp",
      "args": [],
      "env": {
        "KLINE_WEB_PROVIDER_BASE_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```

`KLINE_WEB_PROVIDER_BASE_URL` is optional and defaults to
`http://127.0.0.1:8000`. The client launches the MCP server, which uses one shared
async HTTP client for backend requests. The HTTP timeouts are 30 seconds for
GET requests and 90 seconds for POST requests.

## Run with Docker Compose

From the repository root, build and start both services:

```bash
docker compose -f docker/compose.yaml up -d --build
```

Configure your MCP client to use Streamable HTTP at
`http://127.0.0.1:9101/mcp`. Compose publishes this endpoint on the host
loopback interface. The MCP container connects to the backend at
`http://kline-web-provider:8000` on the Compose network.

## Read a resource

Use a client that supports MCP resources. List resources to discover the index
and health check, then list resource templates to discover the parameterized
data requests. Read a concrete URI such as one of these:

| URI | Response |
| --- | --- |
| `kline-web-provider://health` | Backend health response |
| `kline-web-provider://klines/BTCUSDT/2026-11-17T18:00:00Z/10/3` | CSV |
| `kline-web-provider://klines-jsonl/meta/BTCUSDT/2026-11-17T18:00:00Z/10/3/true/false` | JSON Lines with retrieval metadata and carry-forward enabled |

If a data read fails, first try the health resource. If that also fails, check
that the backend is running and that your MCP client passes the correct base
URL. For data requests, choose a date covered by the backend archive.

## Exposed resources

- `kline-web-provider://index` -> `GET /`
- `kline-web-provider://health` -> `GET /health`
- `kline-web-provider://klines/{symbol}/{date}/{window}/{clusters}` -> `POST /klines`
- `kline-web-provider://klines/meta/{symbol}/{date}/{window}/{clusters}` -> `POST /klines?includeConfigMeta=true`
- `kline-web-provider://klines-jsonl/{symbol}/{date}/{window}/{clusters}/{carry_forward}/{gain}` -> `POST /klines-jsonl`
- `kline-web-provider://klines-jsonl/meta/{symbol}/{date}/{window}/{clusters}/{carry_forward}/{gain}` -> `POST /klines-jsonl?includeConfigMeta=true`
- `kline-web-provider://indi-jsonl/{symbol}/{date}/{window}/{clusters}` -> `POST /indi-jsonl`
- `kline-web-provider://indi-jsonl/meta/{symbol}/{date}/{window}/{clusters}` -> `POST /indi-jsonl?includeConfigMeta=true`

Every data URI requires a symbol, an RFC 3339 timestamp, a positive
integer `window` in minutes, and a positive integer `clusters` up to 50,000.
The `klines-jsonl` templates also require `carry_forward` and `gain`, each
written as `true` or `false`. Carry-forward fills missing intervals, and gain
calculates changes between consecutive rows. The `meta` variants prepend a
JSON line with the resolved retrieval configuration. See the
[backend endpoint documentation](../../projects/kline-web-provider/README.md)
for the output fields and aggregation rules.
