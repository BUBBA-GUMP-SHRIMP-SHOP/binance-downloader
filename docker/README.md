# kline-web-provider container

Start the service on port 9001 with the host archive directory and automatic
restarts:

```bash
cargo build --locked --release -p kline-web-provider
cd docker
docker compose up -d --build
```

Compose mounts `/home/jbc/.local/share/binance-archive` at `/app/data` and runs
the service as its owner's UID/GID 1000 so downloads can write to the directory.
The service is available at `http://localhost:9001` and uses `restart: always`.

Build from the workspace root:

```bash
cargo build --locked --release -p kline-web-provider
docker build -f docker/Dockerfile.binary -t kline-web-provider .
docker run --rm -p 8000:8000 -v kline-archives:/app/data kline-web-provider
```

The app runs as UID 10001 from `/app`, listens on port 8000, and stores archives
under `/app/data/data/spot/monthly/klines`. `/app/data` is the archive root passed
to `--destination`. A named volume preserves archives between runs. Bind-mounted
directories must be writable by UID 10001.

Arguments after the image name replace the default command. Include the archive
destination when supplying downloader options:

```bash
docker run --rm -p 8000:8000 -v kline-archives:/app/data \
  kline-web-provider --destination /app/data --jobs 8 --quiet
```

## Timeseries and signal provider

From the repository root, start the independent `signal` Compose project.

```bash
docker compose -f docker/signal-compose.yaml up -d --build
docker compose -f docker/signal-compose.yaml ps
curl 'http://127.0.0.2:9002/query_binance_ohlc?groups=6&minutes_per_group=5&low=true&meta=true'
```

The timeseries service defaults to `127.0.0.2:9002` to avoid a Jupyter port conflict.
Set `SIGNAL_TIMESERIES_BIND` to override the host address. The
signal provider exposes Streamable HTTP MCP at `http://127.0.0.1:9102/mcp`.
Clients share one state machine and polling loop. The model and matching
holdout file under `notebooks/models` are mounted read-only. Restart the MCP
container after replacing those files.

Stop only this stack with `docker compose -f docker/signal-compose.yaml down`.

The read-only recommendation WebSocket is at `ws://127.0.0.1:9102/ws`.
