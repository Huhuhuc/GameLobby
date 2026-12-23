FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake python3 python3-venv ca-certificates
WORKDIR /app
COPY requirements-services.txt .
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install -r requirements-services.txt
ENV PATH="/opt/venv/bin:${PATH}"
RUN install -d -o 65534 -g 65534 /records
