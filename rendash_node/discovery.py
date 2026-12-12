"""Local network discovery and subnet-scoped access."""
import ipaddress
import json
import logging
import socket
import subprocess
import sys
import threading

GROUP = "239.255.82.68"
PORT = 9486
QUERY = b"RENDASH_DISCOVER_V1"
LAN_PROOF = "Rendash-LAN-v1"
PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def lan_subnet(host):
    address = ipaddress.IPv4Address(host)
    if not any(address in network for network in PRIVATE):
        raise ValueError("Trust this LAN requires a private LAN IPv4 address. Choose the LAN address under Advanced settings.")
    if sys.platform != "win32":
        raise ValueError("Automatic LAN access is supported by the Windows node.")
    # host has already been parsed as an IPv4 address.
    command = f"(Get-NetIPAddress -AddressFamily IPv4 -IPAddress '{address}' -ErrorAction Stop | Select-Object -First 1).PrefixLength"
    try:
        result = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", command],
                                         text=True, timeout=8, stderr=subprocess.DEVNULL,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        subnet = ipaddress.IPv4Network(f"{address}/{int(result.strip())}", strict=False)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not identify the LAN subnet. Check this PC's LAN IP under Advanced settings, or turn off Trust this LAN.") from exc
    if not any(subnet.subnet_of(network) for network in PRIVATE):
        raise ValueError("LAN access requires a valid private subnet. Turn off Trust this LAN or choose another network interface.")
    return subnet


class Discovery:
    def __init__(self, host, port, subnet):
        self.subnet = subnet
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(("", PORT))
            self.socket.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                   socket.inet_aton(GROUP) + socket.inet_aton(host))
            self.socket.settimeout(1)
            self.reply = json.dumps({"name": socket.gethostname(), "host": host, "port": port,
                                     "protocol": 1}).encode("utf-8")
            self.stopped = threading.Event()
            self.thread = threading.Thread(target=self.serve, name="Rendash discovery", daemon=True)
            self.thread.start()
        except Exception:
            self.socket.close()
            raise

    def serve(self):
        while not self.stopped.is_set():
            try:
                payload, peer = self.socket.recvfrom(64)
                if payload == QUERY and ipaddress.IPv4Address(peer[0]) in self.subnet:
                    self.socket.sendto(self.reply, peer)
            except socket.timeout:
                continue
            except OSError as exc:
                if not self.stopped.is_set():
                    logging.warning("LAN discovery stopped: %s", exc)
                return

    def close(self):
        self.stopped.set()
        self.socket.close()
