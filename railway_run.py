import json, os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import slot as S
import pick
import run

NEED = ["m.json"]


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


def main(env=None, now=None, runner=None):
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    if S.platform(env) != "railway":
        print("runner only", file=sys.stderr)
        return 2
    vol = env.get("RAILWAY_VOLUME_MOUNT_PATH") or ""
    if not vol or not Path(vol).is_dir():
        print("no volume - state would be lost, stop", file=sys.stderr)
        return 2
    base = Path(vol)
    st, out = base / "st", base / "out"
    env["SLOT_CRON"] = derive_slot(env, now)
    repo = env.get("GITHUB_REPO") or "yoohojong/lumen-kit"
    # restore first: a first-ever restore copies the seed over the folder, which would wipe a claim written before it
    print("restore:", S.restore(repo, "st", st, NEED, runner=lambda a: (1, ""), seed=str(Path(__file__).parent / "data" / "s0")))
    slot, why, unread = S.claim_r(env, now, st, runner or S.http_runner, repo, "a.yml")
    print(f"{'go' if slot else 'skip'}: {why}")
    if not slot:
        return 1 if unread else 0
    env["SLOT_OK"] = slot
    out.mkdir(parents=True, exist_ok=True)
    here = Path(__file__).parent / "data"
    r = pick.main(["gate", "--queue", str(here / "q.json"), "--first", str(here / "f.json"), "--state-dir", str(st),
                   "--out", str(out / "t.json"), "--info", str(out / "g.json"), "--now", now.isoformat()])
    info = json.loads((out / "g.json").read_text(encoding="utf-8"))
    if not info.get("go"):
        return r
    scan = out / "칸수집.jsonl"
    rc = run.main(["--targets", str(out / "t.json"), "--out", str(scan), "--max", str(info["cap"])])
    scan.touch()
    pick.main(["record", "--queue", str(here / "q.json"), "--first", str(here / "f.json"), "--state-dir", str(st),
               "--scan", str(scan), "--summary", str(out / "sum.json"), "--gate", str(out / "g.json"),
               "--outcome", "success" if rc == 0 else "failure"])
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
