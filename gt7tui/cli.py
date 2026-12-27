from __future__ import annotations

import argparse
import sys
from typing import Sequence

from .config import build_config, load_file_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gt7tui",
        description=(
            "gt7tui: Visual TUI frontend for Gran Turismo 7 telemetry (PS4).\n"
            "Receives GT7 UDP telemetry, decodes packets, and displays gauges/meters in a terminal UI."
        ),
        epilog=(
            "Examples:\n"
            "  python -m gt7tui --live 192.168.1.50\n"
            "  python -m gt7tui --live 192.168.1.50 --record capture.gt7cap\n"
            "  python -m gt7tui --replay capture.gt7cap\n"
            "  python -m gt7tui --demo\n  python -m gt7tui --live 192.168.1.50 --stream\n\n"
            "Modes are exclusive: --live <PS4_IP>, --demo, or --replay <file>.\n"
            "--record <file> can be used with --live to save raw UDP packets for later replay.\n"
            "Configuration file (optional): ./gt7tui.json (fixed path, JSON).\n"
            "Priority: defaults < gt7tui.json < CLI options.\n"
            "Keys: q quit, r reconnect (live), 1 Overview / 2 Tyres / 3 Detail, ? help, Esc close help."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", metavar="PS4_IP", dest="live_ip", help="Live mode: connect to PS4 GT7 telemetry at given IP address")
    mode.add_argument("--demo", action="store_true", help="Demo mode: show continuously varying mock telemetry (no network)")
    mode.add_argument("--replay", metavar="FILE", dest="replay_path", help="Replay mode: play back a recorded capture file")
    mode.add_argument("--probe", metavar="PS4_IP", dest="probe_ip", help="Probe mode: diagnose live reception (tries each heartbeat, prints what arrives) and exit")
    parser.add_argument("--record", metavar="FILE", dest="record_path", help="Record raw UDP packets to file (live mode only)")
    parser.add_argument("--speed", type=float, default=None, help="Replay speed multiplier (default: 1.0, replay mode)")
    parser.add_argument("--bind", default=None, help="UDP bind address (default: 0.0.0.0)")
    parser.add_argument("--recv-port", type=int, default=None, help="UDP receive port (default: 33740)")
    parser.add_argument("--send-port", type=int, default=None, help="UDP heartbeat destination port (default: 33739)")
    parser.add_argument("--heartbeat", choices=["A", "B", "~"], default=None, help="Heartbeat type: A=0x128, B=0x13C, ~=0x158 (default: ~)")
    parser.add_argument("--timeout", type=float, default=None, help="UDP receive timeout seconds (default: 10.0)")
    parser.add_argument("--refresh-hz", type=float, default=None, help="UI refresh rate upper bound in Hz (default: 20.0)")
    parser.add_argument("--stream", action="store_true", help="Stream/always-on mode: overview only, no tab bar or footer, fixed layout")
    parser.add_argument("--overlay", type=int, nargs="?", const=8777, default=None, metavar="PORT", help="OBS browser-source overlays on http://127.0.0.1:PORT/overlay (also /overlay/21-9, /overlay/4-3)")
    parser.add_argument("--tui", action="store_true", help="Run the TUI as well (default with --overlay: overlay only, no TUI)")
    parser.add_argument("--version", action="store_true", help="Show version and exit")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        from . import __version__

        print(f"gt7tui {__version__}")
        return 0

    if args.probe_ip:
        from .core.probe import run_probe

        return run_probe(
            args.probe_ip,
            recv_port=args.recv_port or 33740,
            send_port=args.send_port or 33739,
        )

    if not args.live_ip and not args.demo and not args.replay_path:
        parser.print_help(sys.stdout)
        return 0

    if args.record_path and not args.live_ip:
        parser.error("--record can only be used with --live")

    if args.demo:
        mode = "demo"
    elif args.replay_path:
        mode = "replay"
    else:
        mode = "live"

    cli = {
        "mode": mode,
        "ps_ip": args.live_ip if args.live_ip else None,
        "bind": args.bind,
        "recv_port": args.recv_port,
        "send_port": args.send_port,
        "heartbeat": args.heartbeat,
        "timeout": args.timeout,
        "refresh_hz": args.refresh_hz,
        "record_path": args.record_path,
        "replay_path": args.replay_path,
        "replay_speed": args.speed,
        "stream": True if args.stream else None,
        "overlay_port": args.overlay,
    }
    file_cfg = load_file_config()
    cfg = build_config(file_cfg=file_cfg, cli=cli)

    if cfg.mode == "live" and not cfg.ps_ip:
        parser.print_help(sys.stdout)
        return 2
    if cfg.mode == "replay" and not cfg.replay_path:
        parser.print_help(sys.stdout)
        return 2

    if cfg.overlay_port and not args.tui:
        # Overlay and TUI are never used together: skip
        # Textual entirely and just feed the overlay.
        return run_overlay_only(cfg)

    from .tui.app import run_app

    run_app(cfg)
    return 0


def run_overlay_only(cfg) -> int:
    import time

    from .core.state import StateStore
    from .overlay import start_overlay

    store = StateStore()
    start_overlay(store, cfg.overlay_port)
    source = None
    if cfg.mode == "demo":
        from .core.demo import DemoSource

        source = DemoSource(store, refresh_hz=cfg.refresh_hz)
    elif cfg.mode == "replay":
        from .core.replay import ReplaySource

        source = ReplaySource(cfg.replay_path, store,
                              speed=cfg.replay_speed)
    else:
        from .core.receiver import LiveReceiver

        source = LiveReceiver(
            ps_ip=cfg.ps_ip,
            bind=cfg.bind,
            recv_port=cfg.recv_port,
            send_port=cfg.send_port,
            timeout=cfg.timeout,
            heartbeat_interval_packets=cfg.heartbeat_interval_packets,
            store=store,
            record_path=cfg.record_path,
            heartbeat=cfg.heartbeat,
        )
    source.start()
    print(f"gt7tui overlay only: http://127.0.0.1:{cfg.overlay_port}/overlay")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        source.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
