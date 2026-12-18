FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
COPY evoke ./evoke
COPY cli.py mcp_server.py web_app.py bridge_client.py miwear_v2.py ./

RUN pip install --no-cache-dir ".[dev]"

RUN mkdir -p /app/static/vendor /app/data \
    && python3 -c "import httpx, pathlib; urls=['https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js','https://unpkg.com/chart.js@4.4.7/dist/chart.umd.min.js']; data=next((r.content for u in urls for r in [httpx.get(u, timeout=20, follow_redirects=True)] if r.status_code==200 and len(r.content)>100000), b''); pathlib.Path('/app/static/vendor/chart.umd.min.js').write_bytes(data) if data else None"

COPY static ./static
COPY tests ./tests

RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app

USER appuser
ENTRYPOINT ["python3", "/app/cli.py"]
