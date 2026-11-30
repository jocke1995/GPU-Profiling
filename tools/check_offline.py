"""Fail the build if the program could talk to the network.

Scans every .py file under scripts/ and rejects imports of networking modules.
Run on every build so a future change can't quietly add an upload path.
"""
import ast
import pathlib
import sys

FORBIDDEN = {
    "socket", "ssl", "http", "urllib", "urllib2", "urllib3", "requests", "httpx", "aiohttp",
    "ftplib", "smtplib", "poplib", "imaplib", "telnetlib", "xmlrpc", "socketserver", "asyncio",
    "websocket", "websockets", "paramiko",
}

root = pathlib.Path(__file__).resolve().parent.parent / "scripts"
bad = []
for f in sorted(root.rglob("*.py")):
    tree = ast.parse(f.read_text(encoding="utf-8"), str(f))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            bad.append(f"{f.name}:{node.lineno}: dynamic __import__")
        for n in names:
            if n.split(".")[0] in FORBIDDEN:
                bad.append(f"{f.name}:{node.lineno}: imports {n}")
        # webbrowser may only be used to open the local report file
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("open", "open_new", "open_new_tab") \
                and getattr(getattr(node.func, "value", None), "id", "") == "webbrowser":
            arg = node.args[0] if node.args else None
            ok = isinstance(arg, ast.BinOp) and isinstance(arg.left, ast.Constant) and arg.left.value == "file://"
            if not ok:
                bad.append(f"{f.name}:{node.lineno}: webbrowser call that is not a local file:// path")

if bad:
    print("Network access found - refusing to build:\n  " + "\n  ".join(bad))
    sys.exit(1)
print(f"OK: no network access in {len(list(root.rglob('*.py')))} files under scripts/")
