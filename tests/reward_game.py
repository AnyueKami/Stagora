"""Local test service and separate client. Only synthetic state."""

import concurrent.futures
import json
import sqlite3
import subprocess
import sys
import socket
import urllib.request
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def serve(db, broken):
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS wallet(balance INTEGER)")
        c.execute("INSERT INTO wallet SELECT 0 WHERE NOT EXISTS(SELECT * FROM wallet)")
        if broken == "restart":
            c.execute("UPDATE wallet SET balance=0")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            with sqlite3.connect(db) as con:
                con.execute("BEGIN IMMEDIATE")
                changed = 0
                if self.path == "/claim":
                    changed = con.execute(
                        "UPDATE wallet SET balance=balance+10 WHERE balance=0 OR ?",
                        (broken == "duplicate",),
                    ).rowcount
                value = con.execute("SELECT balance FROM wallet").fetchone()[0]
            with open(str(Path(db).parent / "server.log"), "a") as log:
                print(self.path, changed, value, file=log)
            self.send_response(200 if self.path in ("/claim", "/login") else 400)
            self.end_headers()
            self.wfile.write(json.dumps([value, changed]).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        print(http.server_port, flush=True)
        http.serve_forever()


def play(folder, broken=""):
    db = str(folder / "wallet.db")

    def start():
        return subprocess.Popen(
            [sys.executable, "-B", __file__, "serve", db, broken],
            stdout=subprocess.PIPE,
        )

    def connect():
        url = "http://127.0.0.1:" + server.stdout.readline().decode().strip()

        def get(action):
            with urllib.request.urlopen(url + "/" + action, timeout=5) as r:
                return json.load(r)

        get.port = int(url.rsplit(":", 1)[1])
        return get

    def stop():
        server.terminate()
        server.wait(5)
        server.stdout.close()

    def storage():
        with sqlite3.connect(db) as c:
            return c.execute("SELECT balance FROM wallet").fetchone()[0]

    server = start()
    try:
        get = connect()
        initial = get("login")[0]
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            results = list(pool.map(get, ["claim"] * 5))
        screen, duplicate = get("claim")
        # simulate losing a response after server commit and reconnecting
        with socket.create_connection(("127.0.0.1", get.port)) as sock:
            sock.sendall(b"GET /claim HTTP/1.0\r\n\r\n")
            sock.recv(1)
        retry = get("claim")
        invalid = 0
        try:
            get("invalid")
        except urllib.error.HTTPError as e:
            invalid = e.code
        before = storage()
        stop()
        server = start()
        get = connect()
        login = get("login")[0]
        return dict(
            initial=initial,
            issued=sum(r[1] for r in results),
            client=screen,
            duplicate=duplicate,
            retry=retry[1],
            invalid=invalid,
            before=before,
            login=login,
            server=get("login")[0],
            storage=storage(),
        )
    finally:
        stop()


EXPECTED = dict(
    initial=0,
    issued=1,
    client=10,
    duplicate=0,
    retry=0,
    invalid=400,
    before=10,
    login=10,
    server=10,
    storage=10,
)

if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(*sys.argv[2:])
    else:
        result = play(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "")
        print(json.dumps(result))
