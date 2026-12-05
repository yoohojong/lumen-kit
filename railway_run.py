import base64, gzip, json, os, sys, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

import slot as S
import pick
import run

NEED = ["m.json"]
DATA = ("q.json", "f.json")
BRANCH, KEEP = "r", 24
BASE_ID = 900000000000
AUTHOR = {"name": "dev", "email": "dev@example.invalid"}


def derive_slot(env, now):
    """Railway has one cron per service, so SLOT_CRON is derived from the clock: the latest slot (HH:15 UTC) that already began."""
    if env.get("SLOT_CRON"):
        return env["SLOT_CRON"]
    best = None
    for c in S.SLOTS:
        s = S.slot_time(c, now)
        if s is not None and (best is None or s > best[0]):
            best = (s, c)
    return best[1] if best else ""


def repo_name(env):
    v = str(env.get("GITHUB_REPO") or "").strip()
    if v:
        return v
    o, n = (str(env.get(k) or "").strip() for k in ("RAILWAY_GIT_REPO_OWNER", "RAILWAY_GIT_REPO_NAME"))
    return f"{o}/{n}" if o and n else ""


def run_id(now):
    """Numeric and always above GitHub run ids, so readers that sort by number keep newest first."""
    return str(BASE_ID + int(now.timestamp()))


def http(token):
    def call(method, path, body=None, raw=False):
        h = {"Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
             "Authorization": f"Bearer {token}", "User-Agent": "lumen-kit"}
        data = None if body is None else json.dumps(body).encode("utf-8")
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(S.GH_API + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                got = r.read()
                return r.status, (got if raw else json.loads(got or b"{}"))
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception:
            return 0, None
    return call


def _ok(code):
    return 200 <= code < 300


def fresh_data(call, repo, dest):
    """Queue files and the turn switch are read from the repo at run start, not from the deployed copy
    (data commits then need no redeploy, so a running scan is never cut). -> turn, or None when unread."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in DATA:
        code, got = call("GET", f"repos/{repo}/contents/data/{name}?ref=main", raw=True)
        if not _ok(code) or not got:
            return None
        (dest / name).write_bytes(got)
    code, got = call("GET", f"repos/{repo}/contents/data/{S.WHERE}?ref=main", raw=True)
    if code == 404:
        return "github"
    if not _ok(code) or got is None:
        return None
    return S.where(got.decode("utf-8", "replace"))


def upload(call, repo, items):
    """items {run id: gz bytes} -> True when branch r holds them. One parentless commit each time (no history piles up);
    the newest KEEP runs stay in the tree, older ones drop out."""
    code, ref = call("GET", f"repos/{repo}/git/ref/heads/{BRANCH}")
    have = {}
    exists = _ok(code) and isinstance(ref, dict)
    if exists:
        head = (ref.get("object") or {}).get("sha")
        code, t = call("GET", f"repos/{repo}/git/trees/{head}?recursive=1")
        if not _ok(code) or not isinstance(t, dict) or t.get("truncated"):
            return False
        for x in t.get("tree") or []:
            p = str(x.get("path") or "").split("/")
            if x.get("type") == "blob" and len(p) == 3 and p[0] == BRANCH and p[1].isdigit():
                have[p[1]] = x["sha"]
    elif code != 404:
        return False
    for rid, data in items.items():
        code, b = call("POST", f"repos/{repo}/git/blobs",
                       {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})
        if not _ok(code) or not isinstance(b, dict) or not b.get("sha"):
            return False
        have[rid] = b["sha"]
    keep = sorted(have, key=int, reverse=True)[:KEEP]
    entries = [{"path": f"{BRANCH}/{i}/칸수집.jsonl.gz", "mode": "100644", "type": "blob", "sha": have[i]} for i in keep]
    code, t = call("POST", f"repos/{repo}/git/trees", {"tree": entries})
    if not _ok(code) or not isinstance(t, dict) or not t.get("sha"):
        return False
    code, c = call("POST", f"repos/{repo}/git/commits",
                   {"message": "update", "tree": t["sha"], "parents": [], "author": AUTHOR, "committer": AUTHOR})
    if not _ok(code) or not isinstance(c, dict) or not c.get("sha"):
        return False
    if exists:
        code, _r = call("PATCH", f"repos/{repo}/git/refs/heads/{BRANCH}", {"sha": c["sha"], "force": True})
    else:
        code, _r = call("POST", f"repos/{repo}/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": c["sha"]})
    return _ok(code)


def send_outbox(call, repo, box):
    """Results not yet handed over wait in the volume outbox and go up on the next try. -> True when nothing is left."""
    files = sorted(box.glob("*.jsonl.gz")) if box.is_dir() else []
    if not files:
        return True
    items = {f.name.split(".")[0]: f.read_bytes() for f in files}
    if not upload(call, repo, items):
        return False
    for f in files:
        f.unlink()
    return True


def main(env=None, now=None, runner=None, call=None):
    """Restore runs before the claim: a first-ever restore copies the seed over the folder, which would wipe a claim written before it."""
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    if S.platform(env) != "railway":
        print("runner only", file=sys.stderr)
        return 2
    vol = env.get("RAILWAY_VOLUME_MOUNT_PATH") or ""
    if not vol or not Path(vol).is_dir():
        print("no volume - state would be lost, stop", file=sys.stderr)
        return 2
    repo = repo_name(env)
    token = str(env.get("GITHUB_TOKEN") or "").strip()
    if not repo or not (token or call):
        print("no repo name or no write token - results could not be handed over, stop", file=sys.stderr)
        return 2
    call = call or http(token)
    base = Path(vol)
    st, out, box, here = base / "st", base / "out", base / "outbox", base / "data"
    turn = fresh_data(call, repo, here)
    if turn is None:
        print("data unread - stop", file=sys.stderr)
        return 1
    late = not send_outbox(call, repo, box)
    if late:
        print("earlier results still not handed over", file=sys.stderr)
    env["SLOT_CRON"] = derive_slot(env, now)
    print("restore:", S.restore(repo, "st", st, NEED, runner=lambda a: (1, ""), seed=str(Path(__file__).parent / "data" / "s0")))
    slot, why, unread = S.claim_r(env, now, st, runner or S.http_runner, repo, "a.yml", turn)
    print(f"{'go' if slot else 'skip'}: {why}")
    if not slot:
        return 1 if unread or late else 0
    env["SLOT_OK"] = slot
    out.mkdir(parents=True, exist_ok=True)
    r = pick.main(["gate", "--queue", str(here / "q.json"), "--first", str(here / "f.json"), "--state-dir", str(st),
                   "--out", str(out / "t.json"), "--info", str(out / "g.json"), "--now", now.isoformat()])
    info = json.loads((out / "g.json").read_text(encoding="utf-8"))
    if not info.get("go"):
        return 1 if late else r
    scan = out / "칸수집.jsonl"
    rc = run.main(["--targets", str(out / "t.json"), "--out", str(scan), "--max", str(info["cap"])])
    scan.touch()
    pick.main(["record", "--queue", str(here / "q.json"), "--first", str(here / "f.json"), "--state-dir", str(st),
               "--scan", str(scan), "--summary", str(out / "sum.json"), "--gate", str(out / "g.json"),
               "--outcome", "success" if rc == 0 else "failure"])
    box.mkdir(parents=True, exist_ok=True)
    rid = run_id(now)
    tmp = box / f"{rid}.part"
    tmp.write_bytes(gzip.compress(scan.read_bytes(), mtime=0))
    os.replace(tmp, box / f"{rid}.jsonl.gz")
    sent = send_outbox(call, repo, box)
    print(f"handover {rid}: {'sent' if sent else 'kept in outbox - next run retries'}")
    return rc or (0 if sent else 1)


if __name__ == "__main__":
    raise SystemExit(main())
