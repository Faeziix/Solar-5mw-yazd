"""Minimal MCP stdio client for CADCraft (cadcraft-cli mcp).

The same tools Claude Code gets when the `cadcraft` MCP server is connected:
execute, command_line, script, inspect_drawing, query_entities, find_text,
render, open, save. Here a Python script drives them so a whole sheet set can
be rebuilt from the project model in one run.

CADCraft accepts some mistakes without complaint (a misspelt parameter, a
result with "ignored" keys), so this client checks every execute call against
the parameter list from list_commands and refuses anything it would drop.
"""
from __future__ import annotations

import base64
import json
import re
import selectors
import subprocess
import time


class CadError(RuntimeError):
    pass


class Cad:
    def __init__(self, exe="cadcraft-cli", log=False, timeout=60.0, strict=True):
        self.p = subprocess.Popen([exe, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.p.stdout, selectors.EVENT_READ)
        self.i = 0
        self.log = log
        self.timeout = timeout
        self.params: dict[str, set[str] | None] = {}
        try:
            self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "solar-5mw-yazd", "version": "1"}})
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            if strict:
                for d in self.tool("list_commands"):
                    self.params[d["id"]] = self._param_names(d.get("params") or "")
        except Exception:
            self.close()
            raise

    # ---------------------------------------------------------------- context manager
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ---------------------------------------------------------------- transport
    @staticmethod
    def _param_names(spec: str):
        """Parameter names from a list_commands spec; None when the spec is open-ended."""
        if "<" in spec or "DIM*" in spec:
            return None
        names = set(re.findall(r"[{,|\[]\s*([A-Za-z_][A-Za-z0-9_]*)", spec))
        names |= set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\??\s*:", spec))
        names |= set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\?", spec))
        return names

    def _send(self, msg):
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def _readline(self):
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not self.sel.select(timeout=left):
                raise CadError(f"CADCraft MCP server did not answer within {self.timeout:.0f} s")
            line = self.p.stdout.readline()
            if not line:
                raise CadError("CADCraft MCP server closed")
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                if self.log:
                    print("[cadcraft stdout]", line[:200])

    def _rpc(self, method, params):
        self.i += 1
        my_id = self.i
        self._send({"jsonrpc": "2.0", "id": my_id, "method": method, "params": params})
        while True:
            msg = self._readline()
            if "method" in msg and "id" in msg:      # request from the server (ping, ...)
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                continue
            if msg.get("id") == my_id:
                break
        if "error" in msg:
            raise CadError(f"{method}: {msg['error']}")
        return msg["result"]

    # ---------------------------------------------------------------- tools
    def tool(self, name, **args):
        r = self._rpc("tools/call", {"name": name, "arguments": args})
        texts = [c.get("text", "") for c in r.get("content", []) if c.get("type") == "text"]
        out = "\n".join(texts)
        if r.get("isError") or out.lstrip().lower().startswith("error"):
            raise CadError(f"{name} {json.dumps(args)[:300]} -> {out[:500]}")
        if self.log:
            print(name, json.dumps(args)[:120], "->", out[:160])
        try:
            res = json.loads(out) if out else None
        except json.JSONDecodeError:
            return out
        if isinstance(res, dict) and (res.get("ignored") or res.get("error")):
            raise CadError(f"{name} {json.dumps(args)[:300]} -> CADCraft ignored part of it: {out[:300]}")
        return res

    def x(self, command, **params):
        """execute {command, params}; unknown parameter keys are refused before sending."""
        known = self.params.get(command)
        if self.params and command not in self.params:
            raise CadError(f"unknown CADCraft command {command!r}")
        if known is not None:
            extra = set(params) - known
            if extra:
                raise CadError(f"{command}: parameter(s) {sorted(extra)} not in CADCraft's list {sorted(known)}")
        res = self.tool("execute", command=command, params=params)
        if command == "style" and str(params.get("font", "")).lower().endswith((".ttf", ".otf")):
            st = next((d for d in res.get("styles", []) if d.get("name") == params["name"]), None)
            if not st or not st.get("trueType"):
                raise CadError(f"style {params['name']}: font {params['font']} not found by CADCraft")
        return res

    def render_png(self, path, **kw):
        r = self._rpc("tools/call", {"name": "render", "arguments": kw})
        for c in r.get("content", []):
            if c.get("type") == "image":
                with open(path, "wb") as f:
                    f.write(base64.b64decode(c["data"]))
                return path
        raise CadError(f"render gave no image: {r}")

    def close(self):
        if self.p.poll() is not None:
            return
        try:
            self.p.stdin.close()
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()
