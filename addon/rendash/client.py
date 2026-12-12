"""Streaming HTTP client, intentionally independent of Blender for testing."""
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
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
    def __init__(self, host, port, token, timeout=6):
        host = host.strip()
        if not host or any(c in host for c in "/\\@?# \r\n"):
            raise ClientError("Enter an IP address or hostname, without http:// or a path.")
        if not token.strip() or any(c in token for c in "\r\n"):
            raise ClientError("Enter the access token from the node setup window.")
        self.host, self.port, self.token, self.timeout = host, int(port), token.strip(), timeout

    def connection(self, transfer=False):
        # IPv4 is the supported node transport in v0.1.
        try:
            addresses = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        except OSError as exc:
            raise ClientError("Cannot resolve the node address: " + str(exc)) from exc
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
            raise ClientError(message)

    def request(self, method, path, body=None):
        connection = self.connection()
        try:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            connection.request(method, "/v1/" + path, body=data, headers=self.headers())
            response = connection.getresponse()
            self.check(response)
            return json.loads(response.read(4 * 1024 * 1024))
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError("The node did not respond. On Windows, open Rendash Setup and check for Ready to pair. Verify both computers use the same LAN or Tailscale, then retry. " + str(exc)) from exc
        finally:
            connection.close()

    def upload(self, job_id, path, progress=lambda *_: None, stopped=lambda: False, feedback=lambda _: None):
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
        connection = self.connection(transfer=True)
        try:
            headers = {**self.headers(), "Content-Length": str(size), "Content-Type": "application/zip",
                       "X-Content-SHA256": digest.hexdigest()}
            connection.putrequest("PUT", "/v1/jobs/" + job_id + "/upload")
            for key, value in headers.items():
                connection.putheader(key, value)
            connection.endheaders()
            sent = 0
            transfer = TransferFeedback("UPLOADING", "Uploading project", size, feedback)
            with path.open("rb") as f:
                while True:
                    block = f.read(1024 * 1024)
                    if not block:
                        break
                    if stopped():
                        raise ClientError("Upload stopped.")
                    connection.send(block)
                    sent += len(block)
                    progress(sent / size, "Uploading project")
                    transfer.update(sent)
            feedback({"stage": "VERIFYING", "title": "Waiting for node upload verification", "fraction": None})
            response = connection.getresponse()
            self.check(response)
            return json.loads(response.read(65536))
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError("Upload interrupted. Submit again when the connection is restored. " + str(exc)) from exc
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
