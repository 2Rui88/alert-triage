#!/usr/bin/env python3
"""Send a signed, canonical demo alert to the local Alert Triage webhook.

This is a LOCAL DEVELOPMENT / demo helper only. It reads ALERT_WEBHOOK_SECRET
from the process environment or the repository-root `.env` (never prints it)
and signs the request exactly like a real sender:

    X-Alert-Timestamp: <unix seconds>
    X-Alert-Signature: sha256=<hex(HMAC-SHA256(secret, "{timestamp}.{raw_body}"))>

Target: POST <base-url>/api/v1/webhooks/alerts/<source>
The default payload matches the "order-monitor" source mapping in
config/alert_sources.yaml. Sending the same fingerprint twice should return
200/duplicate and must not create a second incident or investigation; use
--unique to generate a new fingerprint.

Examples (run from the repository root):
    python scripts/send_test_alert.py --base-url http://127.0.0.1:8000
    python scripts/send_test_alert.py --base-url http://127.0.0.1:8080
    python scripts/send_test_alert.py --base-url http://127.0.0.1:8080 --unique
    python scripts/send_test_alert.py --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = "order-monitor"


def _read_dotenv_value(path: Path, name: str) -> str | None:
    """Read one KEY=VALUE from a .env file without loading anything else."""
    if not path.is_file():
        return None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() != name:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        return value
    return None


def resolve_secret(explicit: str | None, dotenv_path: Path) -> str:
    secret = explicit or os.environ.get("ALERT_WEBHOOK_SECRET")
    if not secret:
        secret = _read_dotenv_value(dotenv_path, "ALERT_WEBHOOK_SECRET")
    if not secret:
        raise SystemExit(
            "ALERT_WEBHOOK_SECRET is not set. Copy .env.example to .env "
            "(scripts/bootstrap.ps1) or pass --secret / set the environment variable."
        )
    if secret.startswith("dev-"):
        raise SystemExit(
            "Refusing a secret that starts with 'dev-': production assertions treat it as a "
            "development default. Use the local placeholder from .env.example or a real secret."
        )
    return secret


def build_payload(args: argparse.Namespace) -> dict[str, Any]:
    fingerprint = args.fingerprint
    if args.unique:
        fingerprint = f"{fingerprint}-{int(time.time() * 1000)}"
    starts_at = args.starts_at or datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {
        "id": args.source_alert_id or f"local-demo-{int(time.time())}",
        "fingerprint": fingerprint,
        "status": args.status,
        "alert_name": args.alert_name,
        "title": args.title,
        "description": args.description,
        "service": args.service,
        "environment": args.environment,
        "severity": args.severity,
        "starts_at": starts_at,
        "labels": {
            "demo": "true",
            "source": "scripts/send_test_alert.py",
        },
    }


def sign(secret: str, timestamp: str, body: bytes) -> str:
    signed_payload = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send a signed local demo alert to /api/v1/webhooks/alerts/<source>.",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("ALERT_DEMO_BASE_URL", "http://127.0.0.1:8000"),
        help="API origin: http://127.0.0.1:8000 (host API) or http://127.0.0.1:8080 (Compose frontend).",
    )
    parser.add_argument(
        "--source", default=DEFAULT_SOURCE, help="Alert source name from config/alert_sources.yaml."
    )
    parser.add_argument(
        "--secret", default=None, help="Webhook HMAC secret (default: env or repo-root .env)."
    )
    parser.add_argument("--dotenv", default=str(REPO_ROOT / ".env"), help="Path to the local .env file.")
    parser.add_argument("--service", default="order-service")
    parser.add_argument("--environment", default="development")
    parser.add_argument("--severity", default="high", choices=["critical", "high", "medium", "low"])
    parser.add_argument("--status", default="firing", choices=["firing", "resolved"])
    parser.add_argument("--alert-name", default="OrderServiceHighLatency")
    parser.add_argument("--title", default="订单服务接口延迟升高（本地演示告警）")
    parser.add_argument(
        "--description",
        default="本地演示：order-service P95 延迟持续高于阈值，请求排查下单链路。",
    )
    parser.add_argument("--fingerprint", default="local-demo-order-service-latency")
    parser.add_argument("--source-alert-id", default=None)
    parser.add_argument("--starts-at", default=None, help="ISO-8601 UTC time; defaults to now.")
    parser.add_argument(
        "--unique", action="store_true", help="Append a timestamp so a new incident is created."
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the payload and signature, do not send."
    )
    parser.add_argument("--timeout", type=float, default=10.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # Keep Chinese demo text readable when stdout/stderr are piped or the
    # Windows console uses a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")
    args = parse_args(argv)
    secret = resolve_secret(args.secret, Path(args.dotenv))
    payload = build_payload(args)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = sign(secret, timestamp, body)
    url = args.base_url.rstrip("/") + "/api/v1/webhooks/alerts/" + urllib.parse.quote(args.source, safe="")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "X-Alert-Timestamp": timestamp,
        "X-Alert-Signature": signature,
        "User-Agent": "alert-triage-local-demo/1.0",
    }

    if args.dry_run:
        print(f"POST {url}")
        print(f"X-Alert-Timestamp: {timestamp}")
        print(f"X-Alert-Signature: {signature}")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            status = response.status
            response_body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        response_body = exc.read().decode("utf-8", errors="replace")
        print(f"HTTP {status} from {url}", file=sys.stderr)
        print(response_body, file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"Cannot reach {url}: {exc.reason}", file=sys.stderr)
        print(
            "Is the API running? Host: scripts/run-api.ps1; Compose: docker compose ... up -d",
            file=sys.stderr,
        )
        return 1

    print(f"HTTP {status} from {url}")
    print(response_body)
    if status not in (200, 202):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
