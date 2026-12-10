"""Async Night 0 replay harness (CLI runnable against any live URL + pytest E2E)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx

NIGHT0_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def diff_expected(exp: dict[str, Any], got_status: int, got: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    bad: list[tuple[str, Any, Any]] = []
    if got_status != exp["status"]:
        bad.append(("status", exp["status"], got_status))
    for k, v in exp["body"].items():
        if k == "explanation":
            if not isinstance(got.get("explanation"), str) or not got["explanation"]:
                bad.append(("explanation", "non-empty str", got.get("explanation")))
            continue
        if k == "facts":
            for fk, fv in v.items():
                got_f = got.get("facts", {})
                if fk not in got_f or got_f[fk] != fv:
                    bad.append((f"facts.{fk}", fv, got_f.get(fk, "<missing>")))
        elif got.get(k) != v:
            bad.append((k, v, got.get(k)))
    return bad


async def _send_one(
    client: httpx.AsyncClient,
    url: str,
    delivery: dict[str, Any],
    delay: float = 0.0,
) -> tuple[dict[str, Any], int, dict[str, Any]]:
    if delay > 0:
        await asyncio.sleep(delay)
    resp = await client.post(url, json=delivery["event"], timeout=10.0)
    return delivery, resp.status_code, resp.json()


async def replay_night0(client: httpx.AsyncClient, base_url: str = "http://test") -> list[tuple[int, str, list]]:
    """Replay Night_Watch_Night_0.json deliveries and return list of (seq, type, failures)."""
    data = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]
    waves = data["waves"]
    url = f"{base_url.rstrip('/')}/decide"

    errors: list[tuple[int, str, list]] = []
    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        if d["wave"] == "ooo":
            block_idx = d["block"]
            block = [x for x in deliveries[i:] if x["wave"] == "ooo" and x["block"] == block_idx]
            order = waves[block_idx]["order"]
            by_seq = {x["event"]["seq"]: x for x in block}
            results = await asyncio.gather(
                *(_send_one(client, url, by_seq[seq], delay=0.05 * n) for n, seq in enumerate(order))
            )
            i += len(block)
        else:
            results = [await _send_one(client, url, d)]
            i += 1

        for item, status, body in results:
            bad = diff_expected(item, status, body)
            if bad:
                errors.append((item["event"]["seq"], item["event"]["type"], bad))
    return errors


async def _main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    async with httpx.AsyncClient() as client:
        h = await client.get(f"{base.rstrip('/')}/health", timeout=10.0)
        print("HEALTH:", h.status_code, h.json())
        errs = await replay_night0(client, base)
        if errs:
            for seq, typ, bad in errs:
                print(f"FAIL seq={seq} type={typ}: {bad}")
            return 1
        print("NIGHT 0 REPLAY: ALL PASSED (0 failures)")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
