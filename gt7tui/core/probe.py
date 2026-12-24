from __future__ import annotations

import socket
import time

from .protocol import decrypt_packet_auto


def run_probe(ps_ip: str, recv_port: int = 33740, send_port: int = 33739,
              seconds_each: float = 4.0) -> int:
    """Diagnose live reception: try each heartbeat type and report what
    (if anything) comes back. Returns 0 when telemetry was received."""
    print(f"probe: PS4={ps_ip} send_port={send_port} recv_port={recv_port}")
    probe_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe_sock.connect((ps_ip, send_port))
        print(f"probe: local address toward PS4 = {probe_sock.getsockname()[0]}")
    except OSError as e:
        print(f"probe: cannot determine local address: {e}")
    finally:
        probe_sock.close()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("0.0.0.0", recv_port))
    except OSError as e:
        print(f"probe: cannot bind UDP {recv_port}: {e}")
        print("probe: another app may already use this port")
        return 2
    sock.settimeout(0.5)
    try:
        for heartbeat in ("~", "B", "A"):
            print(f"probe: sending heartbeat {heartbeat!r}, listening "
                  f"{seconds_each:.0f}s ...")
            deadline = time.time() + seconds_each
            received = 0
            sizes: dict[int, int] = {}
            decrypted_as = ""
            last_send = 0.0
            while time.time() < deadline:
                if time.time() - last_send >= 1.0:
                    sock.sendto(heartbeat.encode("ascii"), (ps_ip, send_port))
                    last_send = time.time()
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                received += 1
                sizes[len(data)] = sizes.get(len(data), 0) + 1
                if received == 1:
                    _, decrypted_as = decrypt_packet_auto(data)
                    print(f"probe: first packet from {addr[0]}:{addr[1]} "
                          f"size={len(data)} decrypts_as={decrypted_as or 'FAILED'}")
            print(f"probe: heartbeat {heartbeat!r}: received={received} "
                  f"sizes={sizes}")
            if received:
                print("probe: OK - telemetry is arriving; "
                      f"use --live {ps_ip} --heartbeat {heartbeat}")
                return 0
    finally:
        sock.close()
    print("probe: no packets received for any heartbeat type")
    print("probe: check: PS4 IP correct / GT7 running on track / "
          "same LAN / Windows Firewall allows Python UDP 33740 inbound")
    return 1
