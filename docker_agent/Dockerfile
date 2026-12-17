FROM python:3.12-slim

RUN pip install --no-cache-dir cryptography protobuf mcp fastapi uvicorn \
    && useradd --create-home --shell /bin/bash appuser

WORKDIR /app
COPY bridge_client.py miwear_v2.py cli.py mcp_server.py web_app.py ./
COPY static ./static
RUN mkdir -p /app/data && chown -R appuser:appuser /app

USER appuser
ENTRYPOINT ["python3", "/app/cli.py"]
