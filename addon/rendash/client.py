"""Streaming HTTP client, intentionally independent of Blender for testing."""
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

try:
    from .feedback import TransferFeedback
except ImportError:  # Standalone protocol tests load this module without bpy.
    import importlib.util
    _spec = importlib.util.spec_from_file_location("rendash_transfer_feedback", Path(__file__).with_name("feedback.py"))
    _feedback = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_feedback)
    TransferFeedback = _feedback.TransferFeedback


class ClientError(Exception):
    pass


class TransportError(ClientError):
    """The peer response was unavailable or explicitly temporary."""


def parse_pairing_code(code):
    try:
        value = urlsplit(code.strip())
        if (value.scheme == "rendash" and value.username and value.password is None and value.hostname
                and value.port and not (value.path or value.query or value.fragment)):
            token = unquote(value.username)
            if len(token) >= 32 and not any(character in token for character in "\r\n"):
                return value.hostname, value.port, token
    except ValueError:
        pass
    raise ClientError("Copy the full pairing code from Rendash Setup on Windows, then paste it again.")


class Client:
    def __init__(self, host, port, token, timeout=15):
        host = host.strip()
        if not host or any(c in host for c in "/\\@?# \r\n"):
            raise ClientError("Enter an IP address or hostname, without http:// or a path.")
        if not token.strip() or any(c in token for c in "\r\n"):
            raise ClientError("Enter the access token from the node setup window.")
        self.managed = False
        self.host, self.port, self.token, self.timeout = host, int(port), token.strip(), timeout

    def connection(self, transfer=False):
        # IPv4 is the supported node transport in v0.1.
        try:
            addresses = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        except OSError as exc:
            raise TransportError("Cannot resolve the node address: " + str(exc)) from exc
        allowed = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")]
        address = addresses[0][4][0]
        if not any(ipaddress.ip_address(address) in n for n in allowed):
            raise ClientError("Use a LAN or Tailscale IPv4 address. Public internet endpoints are not supported.")
        return http.client.HTTPConnection(address, self.port, timeout=120 if transfer else self.timeout)

    def headers(self):
        return {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}

    @staticmethod
    def validate_job_id(job_id):
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ClientError("Invalid job ID returned by node.")

    @staticmethod
    def check(response):
        if response.status >= 400:
            data = response.read(65536)
            try:
                message = json.loads(data).get("error", "Request failed")
            except (ValueError, AttributeError):
                message = "HTTP %s" % response.status
            if response.status == 401:
                message = "The node rejected the access token. Copy a new pairing code from Rendash Setup on Windows and pair again."
            if response.status in {408, 429, 502, 503, 504}:
                raise TransportError(message)
            raise ClientError(message)

    def request(self, method, path, body=None):
        # Job creation is not idempotent. Retry only operations with a stable identity.
        retryable = not self.managed and (method == "GET" or path == "outputs/check" or path.endswith("/commit"))
        for attempt in range(3 if retryable else 1):
            try:
                return self._request(method, path, body)
            except TransportError:
                if not retryable or attempt == 2:
                    raise
                time.sleep(1 << attempt)

    def _request(self, method, path, body):
        connection = self.connection()
        if path.endswith(("/files","/verify-frames","/repair")):
            connection.timeout = 600
        try:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            connection.request(method, "/v1/" + path, body=data, headers=self.headers())
            response = connection.getresponse()
            self.check(response)
            raw = response.read(32 * 1024 * 1024)
            if len(raw) != int(response.getheader("Content-Length", len(raw))):
                raise TransportError("Incomplete reply. Reconnecting.")
            return json.loads(raw)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise TransportError("The node did not respond. On Windows, open Rendash Setup and check for Ready to pair. Verify both computers use the same LAN or Tailscale, then retry. " + str(exc)) from exc
        finally:
            connection.close()

    def upload(self, job_id, path, progress=lambda *_: None, stopped=lambda: False, feedback=lambda _: None, chunk_size=0):
        self.validate_job_id(job_id)
        path = Path(path)
        size = path.stat().st_size
        hashing = TransferFeedback("CHECKSUM", "Checking project checksum", size, feedback)
        digest = hashlib.sha256()
        checked = 0
        with path.open("rb") as f:
            while True:
                block = f.read(1024 * 1024)
                if not block:
                    break
                if stopped():
                    raise ClientError("Upload stopped.")
                digest.update(block)
                checked += len(block)
                hashing.update(checked)
        checksum = digest.hexdigest()
        if chunk_size:
            return self._upload_chunks(job_id, path, size, checksum, chunk_size, progress, stopped, feedback)
        # Older nodes accept a single PUT. Read back a lost acknowledgement before replaying it.
        for attempt in range(3):
            try:
                return self._upload_stream(job_id, path, size, checksum, progress, stopped, feedback)
            except TransportError:
                if stopped():
                    raise ClientError("Upload stopped.")
                feedback({"stage": "VERIFYING", "title": "Connection interrupted. Checking the remote upload", "fraction": None})
                job = self.request("GET", "jobs/" + job_id)
                if job.get("uploaded"):
                    return job
                if job["status"] != "Preparing" or attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    def _upload_chunks(self, job_id, path, size, checksum, chunk_size, progress, stopped, feedback):
        if type(chunk_size) is not int or not 1 <= chunk_size <= 8 * 1024 * 1024:
            raise ClientError("Unsupported upload chunk size. Update the render node.")
        route = "/v1/jobs/" + job_id + "/"
        def checkpoint():
            job = self.request("GET","jobs/" + job_id)
            if (job["id"] != job_id or job.get("upload_total",size) != size
                    or job.get("upload_sha256",checksum) != checksum):
                raise ClientError("Remote package differs. Cancel and submit a fresh project.")
            if job["status"] in {"Cancelled","Failed"}:
                raise ClientError(job.get("error") or "This upload was cancelled.")
            pos = job.get("upload_offset",0)
            if type(pos) is not int or not 0 <= pos <= size or (pos != size and pos % chunk_size):
                raise ClientError("Invalid node checkpoint. Cancel and submit again.")
            return pos, job
        offset, remote = checkpoint()
        if remote.get("uploaded"):
            return remote
        progress(offset / size, "Uploading project")
        transfer = TransferFeedback("UPLOADING", "Uploading project", size, feedback, initial=offset)
        with path.open("rb") as f:
            while True:
                verifying = offset == size
                if verifying:
                    feedback({"stage": "VERIFYING", "title": "Verifying complete project on render PC", "fraction": None})
                    block, headers = b"{}", self.headers()
                else:
                    f.seek(offset)
                    block = f.read(min(chunk_size, size - offset))
                    if not block:
                        raise ClientError("Local package changed during upload. Submit again.")
                    headers = {**self.headers(), "Content-Type": "application/octet-stream",
                               "X-Upload-Offset": str(offset), "X-Upload-Size": str(size),
                               "X-Content-SHA256": checksum, "X-Chunk-SHA256": hashlib.sha256(block).hexdigest()}
                for attempt in range(1 if self.managed else 5):
                    if stopped():
                        raise ClientError("Upload stopped.")
                    connection = self.connection(transfer=True)
                    try:
                        connection.connect()
                        connection.sock.settimeout(600 if verifying else 120)
                        connection.request("POST" if verifying else "PUT", route + ("verify-upload" if verifying else "upload-chunk"),
                                           body=block, headers=headers)
                        response = connection.getresponse()
                        self.check(response)
                        reply = json.loads(response.read(65536))
                        break
                    except (TransportError, OSError, ValueError, http.client.HTTPException) as exc:
                        connection.close()
                        if self.managed:
                            raise TransportError("Connection interrupted. Checking confirmed bytes on reconnect.") from exc
                        pos, job = checkpoint()
                        if job.get("uploaded"):
                            return job
                        if not verifying and pos == offset + len(block):
                            reply = {"offset":pos}
                            break
                        if pos != offset:
                            raise ClientError("Upload checkpoint changed. Refresh this job.")
                        if attempt == 4:
                            raise TransportError(f"Connection interrupted after five attempts. Confirmed {offset:,} of {size:,} bytes. Check the node and Tailscale connection.") from exc
                        feedback({"stage": "VERIFYING" if verifying else "UPLOADING",
                                  "title": f"Reconnecting · retry {attempt + 1}/4", "fraction": offset / size,
                                  "bytes_done": offset, "bytes_total": size})
                        time.sleep(2 ** attempt)
                    finally:
                        connection.close()
                if verifying:
                    if not reply.get("uploaded"):
                        raise ClientError("The node did not verify the package.")
                    return reply
                if reply.get("offset") != offset + len(block):
                    raise ClientError("The node returned an unexpected upload offset. Refresh Jobs and retry.")
                offset += len(block)
                progress(offset / size, "Uploading project")
                transfer.update(offset, force=True)

    def _upload_stream(self, job_id, path, size, checksum, progress, stopped, feedback):
        connection = self.connection(transfer=True)
        try:
            headers = {**self.headers(), "Content-Length": str(size), "Content-Type": "application/zip",
                       "X-Content-SHA256": checksum}
            connection.putrequest("PUT", "/v1/jobs/" + job_id + "/upload")
            for key, value in headers.items():
                connection.putheader(key, value)
            connection.endheaders()
            sent = 0
            transfer = TransferFeedback("UPLOADING", "Uploading project", size, feedback)
            with path.open("rb") as f:
                while True:
                    block = f.read(64 * 1024)
                    if not block:
                        break
                    if stopped():
                        raise ClientError("Upload stopped.")
                    connection.send(block)
                    sent += len(block)
                    progress(sent / size, "Uploading project")
                    transfer.update(sent)
            feedback({"stage": "VERIFYING", "title": "Waiting for node upload verification", "fraction": None})
            if connection.sock:
                connection.sock.settimeout(600)
            response = connection.getresponse()
            self.check(response)
            return json.loads(response.read(65536))
        except (OSError, http.client.HTTPException) as exc:
            raise TransportError("Upload interrupted. Submit again when the connection is restored. " + str(exc)) from exc
        finally:
            connection.close()

    def download(self, job_id, name, destination, progress=lambda *_: None, stopped=lambda: False, feedback=lambda _: None):
        self.validate_job_id(job_id)
        # Use a node-generated job ID directory and validate any server filename.
        if name is not None and (not name or Path(name).name != name or any(c in name for c in "/\\:\x00") or name in {".", ".."}):
            raise ClientError("Unsafe output filename returned by node.")
        path = "jobs/" + job_id + ("/archive" if name is None else "/files/" + quote(name, safe=""))
        destination = Path(destination)
        if destination.is_symlink() or destination.with_suffix(destination.suffix + ".part").is_symlink():
            raise ClientError("Choose a destination that is not a symbolic link.")
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ClientError("Choose a writable Download Folder under Connection settings, then download again. " + str(exc)) from exc
        part = destination.with_suffix(destination.suffix + ".part")
        connection = self.connection(transfer=True)
        try:
            connection.request("GET", "/v1/" + path, headers=self.headers())
            response = connection.getresponse()
            self.check(response)
            size = int(response.getheader("Content-Length", "0"))
            downloaded = 0
            transfer = TransferFeedback("DOWNLOADING", "Downloading result", size, feedback)
            with part.open("wb") as f:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    if stopped():
                        raise ClientError("Download stopped.")
                    f.write(block)
                    downloaded += len(block)
                    progress(downloaded / size if size else 0, "Downloading result")
                    transfer.update(downloaded)
            if size and downloaded != size:
                raise ClientError("Download incomplete. Try again.")
            os.replace(part, destination)
            return str(destination)
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError("Download failed. Check the connection and free space in the Download Folder, then retry. " + str(exc)) from exc
        finally:
            connection.close()
            part.unlink(missing_ok=True)

    def fetch(self, job_id, item, dest, stopped, notify):
        """Fetch a versioned file. A partial is valid only for this SHA-256."""
        self.validate_job_id(job_id)
        name, size, sha = item["name"], item["size"], item["sha256"]
        if (not re.fullmatch(r"frame_-?[0-9]+\.[a-zA-Z0-9]{1,10}",name)
                or not re.fullmatch("[0-9a-f]{64}",sha) or type(size) is not int or size <= 0):
            raise ClientError("Unexpected file metadata. Verify frames and retry.")
        part = dest.with_name("." + name + "." + sha + ".part")
        if dest.is_symlink() or part.is_symlink() or dest.parent.resolve() != dest.parent:
            raise ClientError("Remove links from the download destination.")
        if dest.exists():
            if dest.stat().st_size == size and file_digest(dest) == sha:
                return str(dest)
            raise ClientError("Move the different local file before retrying: " + str(dest))
        pos = part.stat().st_size if part.exists() else 0
        if pos > size:
            raise ClientError("Local partial is too long. Cancel this download and start it again.")
        etag = '"' + sha + '"'
        if pos < size:
            connection = self.connection(transfer=True)
            try:
                headers = self.headers()
                if pos:
                    headers.update({"Range":f"bytes={pos}-","If-Range":etag})
                try:
                    connection.request("GET","/v1/jobs/"+job_id+"/files/"+quote(name,safe=""),headers=headers)
                    response = connection.getresponse()
                    self.check(response)
                except (OSError, http.client.HTTPException) as exc:
                    raise TransportError("Connection lost during download.") from exc
                if (response.getheader("ETag") != etag or response.status != (206 if pos else 200)
                        or response.getheader("Content-Length") != str(size-pos)
                        or pos and response.getheader("Content-Range") != f"bytes {pos}-{size-1}/{size}"):
                    raise ClientError("File version or byte range changed. Cancel and refresh View Results.")
                with part.open("ab" if pos else "wb") as target:
                    while pos < size:
                        if stopped():
                            raise ClientError("Download stopped.")
                        try:
                            block = response.read(min(1024**2,size-pos))
                        except (OSError,http.client.HTTPException) as exc:
                            raise TransportError("Download interrupted.") from exc
                        if not block:
                            raise TransportError("Download incomplete. Waiting for the node.")
                        target.write(block)
                        pos += len(block)
                        notify(pos,size)
                    target.flush()
                    os.fsync(target.fileno())
            finally:
                connection.close()
        if part.stat().st_size != size or file_digest(part) != sha:
            part.unlink(missing_ok=True)
            raise ClientError("File checksum mismatch. Retry to fetch a clean copy.")
        os.replace(part,dest)
        return str(dest)


def file_digest(path, stopped=lambda: False):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024**2), b""):
            if stopped():
                raise ClientError("Transfer stopped.")
            h.update(block)
    return h.hexdigest()
