"""Закрытый mTLS JSON RPC v1; клиент проверяется по CA и точному CN."""

import argparse
import json
import os
import signal
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .diagnostics import configure, emit
from .errors import AgentError, require
from .registry import Registry
from .runtime import Runtime
from .service import Service
from .storage import Storage

# A 16 MiB workspace file expands to ~22 MiB of Base64 plus its envelope.
MAX_BODY = 24 * 1024 * 1024


def common_name(certificate):
    """Не считать доверие CA разрешением на выполнение команд Backend."""
    names = [value for group in certificate.get("subject", ())
             for key, value in group if key == "commonName"]
    return names[0] if len(names) == 1 else None


def load_config(path):
    """Fail closed, если Node настроен на административный Storage cert."""
    config = json.loads(Path(path).read_text())
    require(set(config) - {"max_sessions", "terminal_images", "terminal_network", "hide_host_metrics"} == {"node_id", "listen", "port", "state_root", "image",
                            "tls", "backend_cn", "storage"},
            "InvalidConfig", 400)
    require(type(config.get('hide_host_metrics',False)) is bool, 'InvalidResourceIsolation',400)
    require(type(config.get("max_sessions", 1)) is int and 1 <= config.get("max_sessions", 1) <= 1024, "InvalidCapacity", 400)
    require(config["node_id"].startswith("ocean-node-"), "InvalidNode", 400)
    require(set(config["storage"]) == {"url", "ca", "cert", "key"},
            "InvalidStorageConfig", 400)
    cert = ssl._ssl._test_decode_cert(config["storage"]["cert"])
    require(common_name(cert) == config["node_id"],
            "StorageNodeCertificateRequired", 400)
    require(config["backend_cn"] != config["node_id"], "InvalidBackendCN", 400)
    return config


def handler_type(service, backend_cn):
    """Создать HTTP handler без global secrets и журналирования bodies."""
    class Handler(BaseHTTPRequestHandler):
        """Допускать только CA-authenticated Backend CN на всех endpoints."""

        def log_message(self, format, *args):
            """Не логировать URI/headers с возможными secrets."""

        def reply(self, status, payload):
            """Ограниченный JSON ответ, без внутренних exception messages."""
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            """Проверить service identity поверх обязательного mTLS."""
            require(common_name(self.connection.getpeercert()) == backend_cn,
                    "Forbidden", 403)

        def do_GET(self):
            """Live и ready различают доступность процесса и runtime."""
            try:
                self.authorized()
                if self.path == "/v1/live":
                    self.reply(200, {"result": {"version": "0.1.0"}})
                elif self.path == "/v1/inventory":
                    self.reply(200, {"result": service.inventory()})
                elif self.path == "/v1/ready":
                    self.reply(200, {"result": service.ready()})
                else:
                    raise AgentError("NotFound", 404)
            except AgentError as error:
                self.reply(error.status, {"error": {"code": error.code}})

        def do_POST(self):
            """Сохранять envelope и retries в локальном durable journal."""
            try:
                self.authorized()
                require(self.path == "/v1/rpc", "NotFound", 404)
                require(not self.headers.get("Transfer-Encoding"),
                        "ChunkedUnsupported", 400)
                require(self.headers.get_content_type() == "application/json",
                        "JSONRequired", 415)
                length = int(self.headers.get("Content-Length", "0"))
                require(0 < length <= MAX_BODY, "BodyTooLarge", 413)
                request = json.loads(self.rfile.read(length))
                result = service.handle(request)
                self.reply(409 if "error" in result else 200, result)
            except AgentError as error:
                self.reply(error.status, {"error": {"code": error.code}})
            except (ValueError, TypeError):
                self.reply(400, {"error": {"code": "InvalidJSON"}})
            except Exception:
                self.reply(503, {"error": {"code": "Unavailable"}})

    return Handler


class Server(ThreadingHTTPServer):
    """Ограничить handlers и время TLS handshake до allocation thread."""

    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, handler, context):
        self.slots = threading.BoundedSemaphore(16)
        self.context = context
        super().__init__(address, handler)

    def handle_error(self, request, client_address):
        emit("transport.failed", level="ERROR", code="TransportError", outcome_known=False)

    def get_request(self):
        """TLS handshake с timeout; raw listener не блокируется навсегда."""
        connection, address = super().get_request()
        connection.settimeout(10)
        try:
            secure = self.context.wrap_socket(connection, server_side=True)
            return secure, address
        except Exception:
            connection.close()
            raise

    def process_request(self, request, address):
        """Не создавать неограниченное число ожидающих lock handlers."""
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        """Освободить slot независимо от обрыва TLS клиента."""
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def main():
    """Сначала reconciliation, затем API; SIGTERM останавливает writers."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    config = load_config(args.config)
    serve(config, Runtime(config))


def serve(config, runtime):
    """Запустить общий lifecycle/API с выбранным административно runtime."""
    configure()
    registry = Registry(config["state_root"])
    service = Service(
        config, registry, Storage(config["storage"]), runtime,
    )
    service.reconcile()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=config["tls"]["ca"])
    context.load_cert_chain(config["tls"]["cert"], config["tls"]["key"])
    server = Server((config["listen"], config["port"]),
                    handler_type(service, config["backend_cn"]), context)
    stopped = threading.Event()

    def lease_monitor():
        """Останавливать по TTL независимо от storage monitor и RPC lock."""
        while not stopped.wait(1):
            try:
                service.expire_writers()
            except Exception:
                emit("monitor.failed", level="ERROR", code="MonitorFailed", repeat="monitor")
                service.reconciled = False

    def resource_monitor():
        """Проверять revoke/сеть/контейнер/FUSE отдельным потоком."""
        while not stopped.wait(2):
            try:
                if service.lock.acquire(blocking=False):
                    try:
                        service.tick()
                    finally:
                        service.lock.release()
            except Exception:
                emit("monitor.failed", level="ERROR", code="MonitorFailed", repeat="monitor")
                service.reconciled = False

    threading.Thread(target=lease_monitor, daemon=True).start()
    threading.Thread(target=resource_monitor, daemon=True).start()

    def shutdown(signum, frame):
        """Остановить listener вне его потока, иначе shutdown deadlock."""
        service.accepting = False
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        service.accepting = False
        stopped.set()
        server.server_close()
        # Docker находится вне systemd cgroup; явно остановить контейнеры.
        service.reconcile()
        registry.close()


if __name__ == "__main__":
    main()
