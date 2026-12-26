"""A tiny ACP agent for tests: JSON-RPC 2.0, one message per line on stdin/stdout.

Behaviour is picked by the first argument:
  edit     ask permission to edit, read app.txt through the client, write it back with a new line
  outside  try to write a file outside the working folder
  limit    fail the prompt with a usage-limit error
  hang     never finish the prompt until session/cancel arrives
  crash    exit right after initialize
  late_crash  exit when the client requests a session
  noisy    print a log line on stdout before speaking the protocol, then behave like edit
"""

import json
import os
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "edit"
_next = [1000]
_backlog = []


def send(msg):
    msg["jsonrpc"] = "2.0"
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def read():
    if _backlog:
        return _backlog.pop(0)
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)


def call(method, params):
    """Send a request to the client and wait for its answer."""
    _next[0] += 1
    rid = _next[0]
    send({"id": rid, "method": method, "params": params})
    while True:
        msg = read()
        if msg.get("id") == rid and "method" not in msg:
            return msg
        _backlog.append(msg)


def update(sid, **u):
    send({"method": "session/update", "params": {"sessionId": sid, "update": u}})


def say(sid, text):
    update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})


def prompt(rid, params):
    sid = params["sessionId"]
    cwd = SESSIONS[sid]
    if MODE == "limit":
        send({"id": rid, "error": {"code": -32000, "message": "usage limit reached, try again in 3h"}})
        return
    if MODE == "hang":
        while True:
            msg = read()
            if msg.get("method") == "session/cancel":
                send({"id": rid, "result": {"stopReason": "cancelled"}})
                return
    if MODE == "outside":
        r = call("fs/write_text_file", {"sessionId": sid, "path": os.path.join(cwd, "..", "escape.txt"),
                                        "content": "x"})
        say(sid, "outside write " + ("refused" if "error" in r else "allowed"))
        send({"id": rid, "result": {"stopReason": "end_turn"}})
        return
    update(sid, sessionUpdate="tool_call", toolCallId="t1", title="Read app.txt", kind="read", status="pending")
    r = call("fs/read_text_file", {"sessionId": sid, "path": os.path.join(cwd, "app.txt")})
    text = r["result"]["content"]
    update(sid, sessionUpdate="tool_call_update", toolCallId="t1", status="completed")
    update(sid, sessionUpdate="tool_call", toolCallId="t2", title="Edit app.txt", kind="edit", status="pending")
    r = call("session/request_permission", {
        "sessionId": sid, "toolCall": {"toolCallId": "t2"},
        "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "no", "name": "Reject", "kind": "reject_once"}]})
    outcome = r["result"]["outcome"]
    if outcome.get("optionId") == "yes":
        w = call("fs/write_text_file", {"sessionId": sid, "path": os.path.join(cwd, "app.txt"),
                                        "content": text + "edited\n"})
        update(sid, sessionUpdate="tool_call_update", toolCallId="t2",
               status="failed" if "error" in w else "completed")
        say(sid, "done ")
        say(sid, "editing")
    else:
        update(sid, sessionUpdate="tool_call_update", toolCallId="t2", status="failed")
        say(sid, "edit was not allowed; " + params["prompt"][0]["text"][:20])
    send({"id": rid, "result": {"stopReason": "end_turn"}})


SESSIONS = {}


def main():
    if MODE == "noisy":
        print("starting fake agent v1", flush=True)
    while True:
        msg = read()
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            send({"id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {},
                                        "agentInfo": {"name": "fake-agent", "version": "1.0"},
                                        "authMethods": []}})
            if MODE == "crash":
                sys.exit(3)
        elif method == "session/new":
            if MODE == "late_crash":
                sys.exit(3)
            sid = f"s{len(SESSIONS) + 1}"
            SESSIONS[sid] = params["cwd"]
            send({"id": rid, "result": {"sessionId": sid}})
        elif method == "session/set_mode":
            send({"id": rid, "result": {}})
        elif method == "session/prompt":
            prompt(rid, params)
        elif rid is not None:
            send({"id": rid, "error": {"code": -32601, "message": "unknown"}})


if __name__ == "__main__":
    main()
