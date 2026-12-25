"""Shared plumbing for the edge suites: run settings, JSON-RPC over /mcp, reporting and logging."""

import itertools
import json
import os
import re
import time
from pathlib import Path

import httpx

DEFAULT_OUT_DIR = Path(__file__).resolve().parents[1] / "results"

# Read when a client is built or a file is written, so the CLI can aim the suites after import.
settings = {
    "base_url": os.environ.get("EVAL_BASE_URL", "http://localhost:8000").rstrip("/"),
    "out_dir": DEFAULT_OUT_DIR,
    "log_file": None,
}
LOG = []  # (method, tool, http_status, is_error, text, ms) for every MCP call
_id = itertools.count(1)


def configure(base_url=None, out_dir=None, log_file=None):
    """Aim the suites at a host and an output directory; an argument left as None keeps its current value."""
    if base_url is not None:
        settings["base_url"] = base_url.rstrip("/")
    if out_dir is not None:
        settings["out_dir"] = Path(out_dir)
    if log_file is not None:
        settings["log_file"] = Path(log_file)
        settings["log_file"].parent.mkdir(parents=True, exist_ok=True)


def out_path(name) -> Path:
    """Path of an output file; the output directory is created on first use."""
    out_dir = Path(settings["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / name


def log(*parts):
    """Print a line and, when a log file is configured, append it there too."""
    line = " ".join(str(p) for p in parts)
    print(line, flush=True)
    if settings["log_file"]:
        with Path(settings["log_file"]).open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def new_client(**kw) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings["base_url"],
        timeout=90,
        follow_redirects=True,
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        **kw,
    )


class Res:
    """One JSON-RPC response from /mcp, with the pieces the checks need."""

    def __init__(self, status, body, ms, text, headers=None):
        self.status = status
        self.body = body if isinstance(body, dict) else None
        self.ms = ms
        self.raw = text
        self.headers = headers or {}
        result = (self.body or {}).get("result") or {}
        self.rpc_error = (self.body or {}).get("error")
        self.is_error = bool(result.get("isError")) or self.rpc_error is not None or status >= 400
        self.structured = result.get("structuredContent")
        content = result.get("content") or []
        self.text = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
        if self.rpc_error:
            self.text = json.dumps(self.rpc_error)
        self.result = result
        m = re.search(r"\b([A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+)\b", self.text)
        self.code = m.group(1) if m else None

    @property
    def data(self):
        """Structured payload, falling back to the JSON text block."""
        if isinstance(self.structured, dict):
            # FastMCP wraps non-object returns as {"result": ...}
            if set(self.structured) == {"result"}:
                return self.structured["result"]
            return self.structured
        try:
            return json.loads(self.text)
        except Exception:
            return None


async def rpc(client, token, method, params=None, extra_headers=None, auth_header=None):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if auth_header is not None:
        headers["Authorization"] = auth_header
    elif token is not None:
        headers["Authorization"] = f"Bearer {token}"
    headers.update(extra_headers or {})
    payload = {"jsonrpc": "2.0", "id": next(_id), "method": method}
    if params is not None:
        payload["params"] = params
    t0 = time.perf_counter()
    r = await client.post("/mcp", json=payload, headers=headers)
    ms = (time.perf_counter() - t0) * 1000
    body = None
    ct = r.headers.get("content-type", "")
    try:
        if "text/event-stream" in ct:
            datas = [ln[5:].strip() for ln in r.text.splitlines() if ln.startswith("data:")]
            body = json.loads(datas[-1]) if datas else None
        else:
            body = r.json()
    except Exception:
        body = None
    res = Res(r.status_code, body, ms, r.text, dict(r.headers))
    tool = (params or {}).get("name") if isinstance(params, dict) else None
    LOG.append((method, tool, res.status, res.is_error, res.text[:600], ms))
    return res


async def call(client, token, name, **args):
    return await rpc(client, token, "tools/call", {"name": name, "arguments": args})


async def mint(client, diet="veg", allergens=(), city="Bengaluru", budget=500):
    r = await client.post(
        "/api/eval/token", json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}
    )
    r.raise_for_status()
    return r.json()["token"]


class Report:
    def __init__(self):
        self.rows = []
        self.infos = []

    def clear(self):
        self.rows.clear()
        self.infos.clear()

    def check(self, area, name, ok, detail=""):
        self.rows.append({"area": area, "name": name, "ok": bool(ok), "detail": str(detail)[:400]})
        tail = f" -- {detail}" if (detail and not ok) else ""
        log(("PASS " if ok else "FAIL ") + f"[{area}] {name}{tail}")

    def info(self, area, name, detail=""):
        self.infos.append({"area": area, "name": name, "detail": str(detail)[:600]})
        log(f"INFO [{area}] {name} -- {detail}")

    def summary(self):
        areas = {}
        for r in self.rows:
            a = areas.setdefault(r["area"], {"pass": 0, "fail": 0})
            a["pass" if r["ok"] else "fail"] += 1
        return areas

    def log_totals(self, noun="checks"):
        fails = [r for r in self.rows if not r["ok"]]
        log(f"\nTOTAL {len(self.rows) - len(fails)}/{len(self.rows)} {noun} passed; {len(fails)} failed")
        for f in fails:
            log("FAILED:", f["area"], "|", f["name"], "|", f["detail"])

    def dump(self, path):
        Path(path).write_text(
            json.dumps({"summary": self.summary(), "rows": self.rows, "infos": self.infos}, indent=2),
            encoding="utf-8",
        )
