"""``python -m skydive_lab``: start the console on http://127.0.0.1:8770."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import webbrowser

from . import __version__
from .config import CONFIG_PATH, Config
from .server import Lab, serve

def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="skydive-lab", description="Network impairment console and Skydive responsiveness lab")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--port", type=int, help="local port (default from config, 8770)")
    p.add_argument("--netem-url", help="skydive-netem base URL, e.g. http://192.168.1.251:8777")
    p.add_argument("--no-browser", action="store_true", help="do not open the console in a browser")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = Config.load()
    if args.port:
        cfg.port = args.port
    if args.netem_url:
        cfg.netem_url = args.netem_url.rstrip("/")
    if not cfg.netem_token:
        logging.warning("No skydive-netem token configured; set netem_token in %s or SKYDIVE_NETEM_TOKEN", CONFIG_PATH)
    lab = Lab(cfg)
    server = serve(lab, cfg.listen, cfg.port)
    lab.start()
    url = f"http://127.0.0.1:{cfg.port}/"
    logging.info("skydive-lab %s on %s (netem %s)", __version__, url, cfg.netem_url or "not configured")

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if not args.no_browser:
        threading.Timer(0.6, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    finally:
        lab.shutdown()  # restores the network if an impairment is engaged
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
