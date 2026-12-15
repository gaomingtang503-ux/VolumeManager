


import json, sqlite3, subprocess, secrets, time, threading, sys, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = os.path.expanduser("~/bus/bus.db")
LOCK = threading.Lock()
con = sqlite3.connect(DB, check_same_thread=False)
con.executescript("""
CREATE TABLE IF NOT EXISTS agents(name TEXT PRIMARY KEY, token TEXT, caps TEXT);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, frm TEXT, to_ TEXT,
  capability TEXT, params TEXT, status TEXT, result TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS memory(agent TEXT, k TEXT, v TEXT, ts REAL, PRIMARY KEY(agent,k));
CREATE TABLE IF NOT EXISTS audit(ts REAL, agent TEXT, action TEXT, detail TEXT);
""")

def sh(cmd, inp=None, t=60):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=t, input=inp)
    return (r.stdout or r.stderr).strip()

def confirm(agent, cap, params):
    out = sh(["termux-dialog", "confirm", "-t", "AI 请求高风险操作",
              "-i", f"{agent} 请求 {cap}\n{json.dumps(params, ensure_ascii=False)[:300]}"], t=120)
    try:
        return json.loads(out).get("text") == "yes"
    except Exception:
        return False

LOW = {
 "battery": lambda p: sh(["termux-battery-status"]),
 "notify":  lambda p: sh(["termux-notification", "-t", str(p.get("title", "AI")), "-c", str(p.get("text", ""))]) or "ok",
 "tts":     lambda p: sh(["termux-tts-speak", str(p.get("text", ""))]) or "ok",
 "clipboard_get": lambda p: sh(["termux-clipboard-get"]),
 "vibrate": lambda p: sh(["termux-vibrate", "-d", "300"]) or "ok",
}
HIGH = {
 "sms_send": lambda p: sh(["termux-sms-send", "-n", str(p["number"]), str(p["text"])]) or "ok",
 "call":     lambda p: sh(["termux-telephony-call", str(p["number"])]) or "ok",
 "clipboard_set": lambda p: sh(["termux-clipboard-set", str(p["text"])]) or "ok",
 "location": lambda p: sh(["termux-location"], t=60),
}

def audit(agent, action, detail=""):
    with LOCK:
        con.execute("INSERT INTO audit VALUES(?,?,?,?)", (time.time(), agent, action, str(detail)[:500]))
        con.commit()

def q(sql, a=()):
    with LOCK:
        cur = con.execute(sql, a); rows = cur.fetchall(); con.commit()
        return rows, cur.lastrowid

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_POST(self):
        tok = self.headers.get("Authorization", "").replace("Bearer ", "")
        rows, _ = q("SELECT name,caps FROM agents WHERE token=?", (tok,))
        if not rows: return self.reply(401, {"error": "unauthorized"})
        me, caps = rows[0][0], json.loads(rows[0][1])
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        p = self.path
        try:
            if p == "/task/create":
                _, tid = q("INSERT INTO tasks(frm,to_,capability,params,status,ts) VALUES(?,?,?,?,?,?)",
                           (me, body["to"], body.get("capability", ""), json.dumps(body.get("params", {})), "pending", time.time()))
                audit(me, "task_create", body); return self.reply(200, {"id": tid})
            if p == "/task/poll":
                r, _ = q("SELECT id,frm,capability,params FROM tasks WHERE to_=? AND status='pending' LIMIT 20", (me,))
                for x in r: q("UPDATE tasks SET status='running' WHERE id=?", (x[0],))
                return self.reply(200, [{"id": x[0], "from": x[1], "capability": x[2], "params": json.loads(x[3])} for x in r])
            if p == "/task/result":
                q("UPDATE tasks SET status='done',result=? WHERE id=? AND to_=?", (json.dumps(body["result"]), body["id"], me))
                return self.reply(200, {"ok": True})
            if p == "/task/status":
                r, _ = q("SELECT status,result FROM tasks WHERE id=? AND frm=?", (body["id"], me))
                return self.reply(200, {"status": r[0][0], "result": r[0][1]} if r else {"error": "not found"})
            if p == "/memory/put":
                q("INSERT OR REPLACE INTO memory VALUES(?,?,?,?)", (me, body["key"], json.dumps(body["value"]), time.time()))
                return self.reply(200, {"ok": True})
            if p == "/memory/get":
                ag = body.get("agent")
                r, _ = q("SELECT agent,k,v FROM memory" + (" WHERE agent=?" if ag else ""), (ag,) if ag else ())
                audit(me, "memory_read", ag or "*")
                return self.reply(200, [{"agent": a, "key": k, "value": json.loads(v)} for a, k, v in r])
            if p == "/agents":
                r, _ = q("SELECT name,caps FROM agents")
                return self.reply(200, [{"name": n, "caps": json.loads(c)} for n, c in r])
            if p == "/exec":
                cap, prm = body["capability"], body.get("params", {})
                if cap not in caps: audit(me, "denied", cap); return self.reply(403, {"error": "capability not granted"})
                if cap in LOW: res = LOW[cap](prm)
                elif cap in HIGH:
                    if not confirm(me, cap, prm): audit(me, "rejected", cap); return self.reply(403, {"error": "user rejected"})
                    res = HIGH[cap](prm)
                else: return self.reply(400, {"error": "unknown capability"})
                audit(me, "exec", f"{cap} {prm}"); return self.reply(200, {"result": res})
            self.reply(404, {"error": "no route"})
        except Exception as e:
            self.reply(500, {"error": str(e)})

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "add":
        name = sys.argv[2]
        caps = sys.argv[3].split(",") if len(sys.argv) > 3 else list(LOW)
        t = secrets.token_urlsafe(24)
        q("INSERT OR REPLACE INTO agents VALUES(?,?,?)", (name, t, json.dumps(caps)))
        print(f"agent={name}\ntoken={t}\ncaps={caps}")
    else:
        print("bus on 127.0.0.1:8765")
        ThreadingHTTPServer(("127.0.0.1", 8765), H).serve_forever()
