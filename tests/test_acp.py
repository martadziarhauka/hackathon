"""Test protokołu ACP end-to-end z atrapą modelu (bez Ollamy) + test UTF-8 dla polskich znaków."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_acp_stdio_protocol():
    tmp = Path(tempfile.mkdtemp(prefix="koordynator_acp_"))   # osobna baza – robocza zostaje nietknięta
    env = dict(
        os.environ,
        PYTHONPATH=str(ROOT / "tests" / "fake_ollama"),
        KOORDYNATOR_MUTE="1",
        KOORDYNATOR_DB=str(tmp / "test.db"),
        KOORDYNATOR_LOGS=str(tmp / "logs"),
        KOORDYNATOR_OUTPUTS=str(tmp / "outputs"),
        KOORDYNATOR_BACKUPS=str(tmp / "backups"),
    )
    subprocess.run([sys.executable, str(ROOT / "main.py"), "--init-db"], check=True, env=env, capture_output=True)
    p = subprocess.Popen(
        [sys.executable, str(ROOT / "main.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )

    def send(obj):
        p.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        p.stdin.flush()

    def read():
        raw = p.stdout.readline()
        assert raw, p.stderr.read().decode("utf-8", "replace")
        line = raw.decode("utf-8")
        assert "\ufffd" not in line, f"Uszkodzone polskie znaki w strumieniu ACP: {line}"
        return json.loads(line)

    try:
        send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {}}})
        r = read()
        assert r["result"]["protocolVersion"] == 1, r
        send({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(ROOT), "mcpServers": []}})
        sid = read()["result"]["sessionId"]
        send({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "Alert RCB: rakiety manewrujące. 120 osób na Placu Politechniki."}],
            },
        })
        updates, permissions = [], []
        while True:
            m = read()
            if m.get("method") == "session/update":
                u = m["params"]["update"]
                updates.append(u["sessionUpdate"])
            elif m.get("method") == "session/request_permission":
                title = m["params"]["toolCall"]["title"]
                assert "\ufffd" not in title, title
                permissions.append(title)
                send({"jsonrpc": "2.0", "id": m["id"], "result": {"outcome": {"outcome": "selected", "optionId": "approve"}}})
            elif m.get("id") == 2:
                assert m["result"]["stopReason"] == "end_turn", m
                break
        # wymagane zgody zarówno przy set_threat (alarm), jak i broadcast_alert (komunikat)
        assert len(permissions) >= 2, permissions
        assert "agent_message_chunk" in updates
    finally:
        if p.stdin:
            p.stdin.close()
        p.wait(5)


if __name__ == "__main__":
    test_acp_stdio_protocol()
    print("ACP TEST OK")
