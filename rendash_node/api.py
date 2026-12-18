import hmac
import ipaddress
import json
import logging
import mimetypes
import re
import socket
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryFile
from urllib.parse import unquote, urlsplit

from . import __version__
from .scripts.integrity import digest
from .discovery import LAN_PROOF
from .jobs import CHUNK_BYTES, JobError, TERMINAL
from .outputs import OutputError, locations, output_parent

LOG = logging.getLogger("rendash")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, config, store, info=None, lan_network=None):
        self.config = config
        self.store = store
        self.info = info or {}
        self.lan_network = lan_network
        self.networks = [ipaddress.ip_network(n) for n in config.allowed_networks]
        self.slots = threading.BoundedSemaphore(12)
        super().__init__((config.host, config.port), Handler)

    def verify_request(self, request, client_address):
        try:
            address = ipaddress.ip_address(client_address[0])
            return (client_address[0] == self.config.host or any(address in n for n in self.networks)
                    or bool(self.lan_network and address in self.lan_network))
        except ValueError:
            return False

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "Rendash/" + __version__
    sys_version = ""
    protocol_version = "HTTP/1.0"  # Close on every response, including rejected bodies.

    def setup(self):
        super().setup()
        self.connection.settimeout(self.server.config.upload_timeout)

    def log_message(self, fmt, *args):
        # Avoid logging request URLs, headers or user-supplied control characters.
        LOG.debug("Request from %s", self.client_address[0])

    def reply(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def length(self, limit):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise JobError("A single Content-Length is required; chunked requests are not supported.", 411)
        size = int(lengths[0])
        if size > limit:
            raise JobError("Request body is too large.", 413)
        return size

    def body(self):
        size = self.length(16384)
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise JobError("Incomplete request body. Reconnect to continue.", 408)
        try:
            return json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise JobError("Invalid JSON request.") from exc

    def stream(self, file, size, content_type="application/octet-stream", etag=None):
        span = self.headers.get("Range") if etag else None
        total = size
        if span and self.headers.get("If-Range",etag) == etag:
            match = re.fullmatch(r"bytes=([0-9]{1,20})-([0-9]{0,20})", span)
            start = int(match[1]) if match else total
            end = min(int(match[2]), total-1) if match and match[2] else total-1
            if not 0 <= start <= end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length","0")
                self.end_headers()
                return
            file.seek(start)
            size = end-start+1
            self.send_response(206)
            self.send_header("Content-Range",f"bytes {start}-{end}/{total}")
        else:
            self.send_response(200)
        if etag:
            self.send_header("ETag",etag)
            self.send_header("Accept-Ranges","bytes")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        while size:
            block = file.read(min(size, 1024 * 1024))
            size -= len(block)
            if not block:
                break
            self.wfile.write(block)

    def dispatch(self):
        try:
            if self.headers.get("Origin"):
                raise JobError("Browser-origin requests are not allowed.", 403)
            auth = self.headers.get("Authorization", "")
            lan_access = (auth == "Bearer " + LAN_PROOF and self.server.lan_network
                          and ipaddress.IPv4Address(self.client_address[0]) in self.server.lan_network)
            if not lan_access and not hmac.compare_digest(auth.encode("utf-8"), ("Bearer " + self.server.config.token).encode("utf-8")):
                raise JobError("Invalid access token.", 401)
            url = urlsplit(self.path)
            if url.query or url.fragment or len(url.path) > 2048:
                raise JobError("Invalid API path.")
            parts = [unquote(p) for p in url.path.strip("/").split("/")]
            method = self.command
            store = self.server.store
            if parts == ["v1", "health"] and method == "GET":
                jobs = store.list()
                return self.reply({"name": "Rendash", "version": __version__, "api_version": 1, "package_schemas": [1, 2],
                                   "status": "Busy" if any(j["status"] not in TERMINAL and j["committed"] for j in jobs) else "Online",
                                   "max_upload_bytes": self.server.config.max_upload_bytes, "upload_chunk_bytes": CHUNK_BYTES,
                                   "node_id": store.node_id,
                                   "capabilities": ["request_id","snapshots","frame_recovery","range_download"],
                                   "cache_limit": store.config.max_cache_bytes,
                                   "lan_access": bool(self.server.lan_network),
                                   "output_locations": list(locations(store.config).values()),
                                   "gpu_backend": self.server.config.gpu_backend, **self.server.info})
            if len(parts)==4 and parts[:2]==["v1","requests"] and parts[3]=="cancel" and method=="POST":
                self.body()
                return self.reply(store.cancel_request(parts[2]))
            if parts == ["v1","snapshots"] and method == "GET":
                return self.reply({"snapshots":store.cache()})
            if len(parts)==4 and parts[:2]==["v1","snapshots"] and parts[3]=="remove" and method=="POST":
                self.body()
                return self.reply(store.evict(parts[2]))
            if parts == ["v1", "outputs", "check"] and method == "POST":
                body = self.body()
                if not isinstance(body, dict):
                    raise JobError("Expected a JSON object.")
                path = output_parent(store.config, body.get("output_location", "default"), body.get("output_subfolder", ""))
                return self.reply({"path": str(path)})
            if parts == ["v1", "jobs"]:
                if method == "GET":
                    return self.reply({"jobs": store.list()})
                if method == "POST":
                    return self.reply(store.create(self.body()), 201)
            if len(parts) >= 3 and parts[:2] == ["v1", "jobs"]:
                job_id = parts[2]
                store.get(job_id)
                if len(parts) == 3 and method == "GET":
                    return self.reply(store.get(job_id))
                if len(parts) == 4:
                    action = parts[3]
                    if action == "upload-chunk" and method == "PUT":
                        size = self.length(CHUNK_BYTES)
                        numbers = [self.headers.get(h, "") for h in ("X-Upload-Offset", "X-Upload-Size")]
                        if not all(re.fullmatch(r"[0-9]{1,20}", v) for v in numbers):
                            raise JobError("Invalid upload range.")
                        return self.reply(store.receive_chunk(job_id, self.rfile, size, *map(int, numbers),
                            self.headers.get("X-Content-SHA256", ""), self.headers.get("X-Chunk-SHA256", "")))
                    if action == "verify-upload" and method == "POST":
                        self.body()
                        return self.reply(store.finish_chunks(job_id))
                    if action == "upload" and method == "PUT":
                        size = self.length(self.server.config.max_upload_bytes)
                        store.receive(job_id, self.rfile, size, self.headers.get("X-Content-SHA256", ""))
                        return self.reply(store.get(job_id))
                    if action in {"commit", "cancel"} and method == "POST":
                        self.body()
                        return self.reply(getattr(store, action)(job_id))
                    if action in {"verify-frames","repair"} and method == "POST":
                        self.body()
                        return self.reply(store.repair(job_id, action=="repair"))
                    if action == "logs" and method == "GET":
                        return self.reply({"text": store.logs(job_id)})
                    if action == "files" and method == "GET":
                        return self.reply({"files": store.files(job_id)})
                    if action == "archive" and method == "GET":
                        if store.get(job_id)["status"] not in TERMINAL:
                            raise JobError("Wait until rendering has stopped.", 409)
                        # Temporary file keeps archive memory usage bounded for animations.
                        with TemporaryFile() as temp:
                            with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
                                for item in store.files(job_id):
                                    z.write(store.file(job_id, item["name"]), item["name"])
                            size = temp.tell()
                            temp.seek(0)
                            return self.stream(temp, size, "application/zip")
                if len(parts) == 5 and parts[3] == "files" and method == "GET":
                    path = store.file(job_id, parts[4])
                    etag = '"' + digest(path) + '"'
                    with path.open("rb") as f:
                        return self.stream(f, path.stat().st_size, mimetypes.guess_type(path.name)[0] or "application/octet-stream", etag)
            raise JobError("API route not found.", 404)
        except OutputError as exc:
            self.reply({"error": str(exc)}, 409)
        except JobError as exc:
            self.reply({"error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except OSError as exc:
            if exc.errno == 28:
                self.reply({"error":"Storage full. Free space on the node and retry."},507)
            else:
                self.reply({"error":"Check the storage drive and write permissions on the node, then retry."},409)
        except ValueError as exc:
            self.reply({"error":str(exc)},409)
        except Exception:
            LOG.exception("Request failed")
            self.reply({"error": "Node error. Check the node's server.log."}, 500)

    do_GET = dispatch
    do_POST = dispatch
    do_PUT = dispatch
