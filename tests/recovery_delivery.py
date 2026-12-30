"""An isolated browser push service and scripted routine recipient, outside both packages."""

import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from docker_server_recovery import Installation, SEED, docker

# Only these disposable Linux containers see the clock advance. Monotonic deadlines
# and the host clock are untouched. PostgreSQL uses gettimeofday, jiff CLOCK_REALTIME.
CLOCK = """
use std::ffi::{c_void, c_int};
extern "C" { fn dlsym(handle: *mut c_void, symbol: *const u8) -> *mut c_void; }
#[no_mangle]
unsafe extern "C" fn clock_gettime(id: c_int, out: *mut i64) -> c_int {
    let next: unsafe extern "C" fn(c_int,*mut i64)->c_int =
        std::mem::transmute(dlsym(-1isize as _, b"clock_gettime\\0".as_ptr()));
    let rc = next(id,out);
    if id == 0 && rc == 0 { *out += 1800; }
    rc
}
#[no_mangle]
unsafe extern "C" fn gettimeofday(out: *mut i64, zone: *mut c_void) -> c_int {
    let next: unsafe extern "C" fn(*mut i64,*mut c_void)->c_int =
        std::mem::transmute(dlsym(-1isize as _, b"gettimeofday\\0".as_ptr()));
    let rc = next(out,zone);
    if rc == 0 { *out += 1800; }
    rc
}
"""

# A routine reaches the worker's scripted model socket. No provider, even a local one.
ENGINE = """
import socket, json, os
sock=socket.socket(socket.AF_UNIX)
sock.bind('/receiver/engine')
os.chmod('/receiver/engine',0o666)
sock.listen()
while True:
    with sock.accept()[0] as client, client.makefile('rw') as stream:
        msg=json.loads(stream.readline())
        print(msg['title'],flush=True)
        print(json.dumps({'op':'result','text':'Received'}),file=stream,flush=True)
"""

# Web Push uses a real P-256 subscription and an encrypted POST. Use the same
# independent RFC 8291 decoder as the browser tests.
RECEIVER = """
import threading, httpx
from http.server import BaseHTTPRequestHandler,HTTPServer
b=Browser()
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        body=self.rfile.read(int(self.headers['content-length']))
        msg=b.read((self.path,dict((k.lower(),v) for k,v in self.headers.items()),body))
        print(msg.get('id','registration'),flush=True)
        self.send_response(201)
        self.end_headers()
server=HTTPServer(('127.0.0.1',9186),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
c=httpx.Client(base_url='http://127.0.0.1:8090',headers={'Origin':'http://127.0.0.1:18443','Host':'127.0.0.1:18443'})
auth=c.post('/api/auth/login',json=dict(email='owner@k1.invalid',password='Synthetic phrase for test installation only'))
c.headers['X-Lumen-CSRF']=auth.raise_for_status().json()['csrf']
c.put('/api/web-push',json=b.registration()).raise_for_status()
print('ready',flush=True)
threading.Event().wait()
"""


class Delivery(Installation):
    def up(self):
        override = self.path / "compose.override.yaml"
        if "LUMEN_TEST_ENGINE" not in override.read_text():
            with override.open("a") as dest:
                for service in ("api", "worker"):
                    dest.write(f"""  {service}:
    environment:
      LUMEN_TEST_WEB_PUSH: http://127.0.0.1:9186
      LUMEN_TEST_ENGINE: /receiver/engine
      LUMEN_OPENCODE_BIN: /bin/false
    volumes:
      - {os.environ["RECOVERY_BACKEND"]}:/usr/local/bin/lumen-backend:ro
      - {self.path.parent}/receiver:/receiver:ro
""")
        super().up()

    def advance(self):
        clock = self.path.parent / "clock.so"
        subprocess.run(["rustc", "--crate-type=cdylib", "-", "-o", clock], text=True, input=CLOCK, check=True)
        override = self.path / "compose.override.yaml"
        text = override.read_text().replace(
            "    environment:\n", "    environment:\n      LD_PRELOAD: /clock.so\n"
        )
        text = text.replace("    volumes:\n", f"    volumes:\n      - {clock}:/clock.so:ro\n")
        override.write_text(
            text
            + f"  db:\n    environment:\n      LD_PRELOAD: /clock.so\n    volumes:\n      - {clock}:/clock.so:ro\n"
        )


def wait(condition):
    for _ in range(150):
        if condition():
            return
        time.sleep(0.4)
    raise AssertionError("Delivery timeout")


def received(name):
    return docker("logs", name).stdout.splitlines()


@contextmanager
def listener(name, python, program, *args):
    docker("run", "--pull=never", "-d", "--rm", "--name", name, *args, *python, "-c", program)
    try:
        yield name
    finally:
        docker("rm", "-f", name, check=False)


@contextmanager
def browser(install, python):
    reader = Path(__file__).with_name("push_browser.py").read_text()
    with listener(
        install.name + "-push",
        python,
        reader + RECEIVER,
        "--network",
        "container:" + install.compose("ps", "-q", "api"),
    ) as name:
        wait(lambda: "ready" in received(name))
        yield name


def engine(install, python):
    return listener(
        install.name + "-engine",
        python,
        ENGINE,
        "--network=none",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{install.path.parent}/receiver:/receiver",
    )


def seed(install):
    install.compose("stop", "worker")
    install.sql(
        SEED.split("INSERT INTO mail_drafts")[0]
        + """
UPDATE mail_accounts SET auth_provider='google';
-- As the version before left it: the follow-up dates have not had their first pass yet.
DELETE FROM service_health WHERE name='followup-since';
INSERT INTO notification_preferences(user_id,delivery)
SELECT id,'{"quiet_from":0,"quiet_until":0,"modes":{"reminder":"immediate"}}' FROM users
ON CONFLICT(user_id) DO UPDATE SET delivery=excluded.delivery;
INSERT INTO inbox_preferences(owner_id,payload)
SELECT id,'{"notify_calendar":true,"notify_followup":true,"poll_minutes":0}' FROM users
ON CONFLICT(owner_id) DO UPDATE SET payload=excluded.payload, processed_at=NULL;
INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,followup_at,snoozed_until)
SELECT gen_random_uuid(),user_id,id,'INBOX',1,i,jsonb_build_object('subject','Mail '||i),
now()+make_interval(mins=>i),now()+make_interval(mins=>i) FROM mail_accounts CROSS JOIN unnest(ARRAY[-5,15]) i;
WITH calendar AS (INSERT INTO inbox_calendars(id,owner_id,title) SELECT gen_random_uuid(),id,'Test' FROM users RETURNING *)
INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at)
SELECT gen_random_uuid(),id,owner_id,jsonb_build_object('title','Calendar '||i,'start',t,'end',t+interval '1 hour',
  'timezone','UTC','all_day',false,'repeat','none','reminder_minutes',120),t,t+interval '1 hour'
FROM calendar CROSS JOIN (SELECT i,date_trunc('second',now())+make_interval(mins=>120+i) t FROM unnest(ARRAY[-5,15]) i) a;
INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,enabled,next_run)
SELECT gen_random_uuid(),id,ROW(id,NULL)::lumen_data_owner,'Delivery','assistant','Test','interval',60,'0 9 * * *','UTC',true,now()-interval '1 minute' FROM users;
INSERT INTO notifications(user_id,title,data_owner,push_pending,push_after,push_mode)
SELECT id,'Held',ROW(id,NULL)::lumen_data_owner,true,now()-interval '1 minute','immediate' FROM users;
COMMIT;
"""
    )


def trigger(install):
    install.sql("UPDATE inbox_preferences SET processed_at=NULL")
    for step in ("dates", "inbox", "routines"):
        install.compose("exec", "-T", "worker", "/usr/local/bin/lumen-backend", "worker", "--once", step)


def deliveries(install, name):
    rows = install.sql("""SELECT id,CASE WHEN title='Held' THEN title ELSE body END FROM notifications
      WHERE source_key LIKE 'inbox:%' OR title='Held' ORDER BY id""")
    ids = dict(row.split("|", 1) for row in rows.splitlines())
    return sorted(ids[i] for i in received(name) if i in ids)
