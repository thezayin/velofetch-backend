import socket
import urllib.request

from prometheus_client import start_http_server

# Ensure worker metrics are registered in the default Prometheus registry
from velofetch.data.datasources import worker as _worker  # noqa: F401


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_worker_prometheus_metrics_endpoint_exposes_worker_gauges() -> None:
    port = _find_free_port()
    server, thread = start_http_server(port, addr="127.0.0.1")
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/metrics", timeout=3
        ) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")
            assert "velofetch_worker_active_jobs" in body
            assert "velofetch_extractions_total" in body
            assert "velofetch_download_merge_seconds" in body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
