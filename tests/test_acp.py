"""Test protokołu ACP end-to-end z atrapą modelu (bez Ollamy)."""
import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import tempfile
_TMP = Path(tempfile.mkdtemp(prefix="koordynator_acp_"))       # osobna baza – robocza zostaje nietknięta
env = dict(os.environ, PYTHONPATH=str(ROOT / "tests" / "fake_ollama"), KOORDYNATOR_MUTE="1",
           KOORDYNATOR_DB=str(_TMP / "test.db"), KOORDYNATOR_LOGS=str(_TMP / "logs"),
           KOORDYNATOR_OUTPUTS=str(_TMP / "outputs"), KOORDYNATOR_BACKUPS=str(_TMP / "backups"))
subprocess.run([sys.executable, str(ROOT / "main.py"), "--init-db"], check=True, env=env, capture_output=True)
p = subprocess.Popen([sys.executable, str(ROOT / "main.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, text=True, env=env)

def send(obj):
    p.stdin.write(json.dumps(obj) + "\n"); p.stdin.flush()

def read():
    line = p.stdout.readline()
    assert line, p.stderr.read()
    return json.loads(line)

send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {}}})
r = read(); assert r["result"]["protocolVersion"] == 1, r; print("initialize OK")
send({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(ROOT), "mcpServers": []}})
sid = read()["result"]["sessionId"]; print("session", sid)
send({"jsonrpc": "2.0", "id": 2, "method": "session/prompt",
      "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "Alert RCB: rakiety manewrujące. 120 osób na Placu Politechniki."}]}})
updates, approved = [], False
while True:
    m = read()
    if m.get("method") == "session/update":
        u = m["params"]["update"]; updates.append(u["sessionUpdate"])
        if u["sessionUpdate"] in ("tool_call", "agent_message_chunk"):
            print("  update:", u["sessionUpdate"], u.get("title") or u.get("content", {}).get("text", "")[:100])
    elif m.get("method") == "session/request_permission":
        print("  PERMISSION:", m["params"]["toolCall"]["title"])
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"outcome": {"outcome": "selected", "optionId": "approve"}}})
        approved = True
    elif m.get("id") == 2:
        print("prompt result:", m["result"]); break
assert approved and "agent_message_chunk" in updates
print("ACP TEST OK")
p.stdin.close(); p.wait(5)
