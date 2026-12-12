"""Discover automatically authorized Rendash nodes on the local LAN."""
import ipaddress
import json
import socket
import time

GROUP = "239.255.82.68"
PORT = 9486
QUERY = b"RENDASH_DISCOVER_V1"
LAN_PROOF = "Rendash-LAN-v1"
PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def discover(stopped, timeout=2.0):
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        # Select the LAN interface and keep the discovery query one hop away.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("192.0.2.1", 9))
            address = route.getsockname()[0]
        if not any(ipaddress.IPv4Address(address) in network for network in PRIVATE):
            return []
        sock.bind((address, 0))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.settimeout(0.35)
        sock.sendto(QUERY, (GROUP, PORT))
        until = time.monotonic() + timeout
        while time.monotonic() < until and not stopped():
            try:
                payload, peer = sock.recvfrom(1024)
                result = json.loads(payload)
                host, port = result["host"], result["port"]
                if (result["protocol"] == 1 and host == peer[0] and type(port) is int and 1 <= port <= 65535
                        and any(ipaddress.IPv4Address(host) in network for network in PRIVATE)):
                    label = "".join(character for character in str(result["name"]) if character.isprintable())[:40]
                    found[(host, port)] = (label or host, host, port)
            except (socket.timeout, UnicodeError, ValueError, KeyError, TypeError):
                continue
    return sorted(found.values())
