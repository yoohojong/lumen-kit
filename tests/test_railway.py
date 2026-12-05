import base64
import gzip
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import slot as S
import run
import railway_run

UTC = timezone.utc
GH = {"GITHUB_ACTIONS": "true"}
RW = {"RAILWAY_PROJECT_ID": "p1", "RAILWAY_ENVIRONMENT_ID": "e1"}


def test_platform_three_ways():
    assert S.platform(GH) == "github"
    assert S.platform(RW) == "railway"
    assert S.platform({}) == ""                                  # home PC -> stop
    assert S.platform({"RAILWAY_PROJECT_ID": "p1"}) == ""        # half ids -> stop
    assert S.platform({"RAILWAY_PROJECT_ID": " ", "RAILWAY_ENVIRONMENT_ID": "e"}) == ""
    assert S.platform({"GITHUB_ACTIONS": "false"}) == ""


def test_outside_stops_run_py():
    for env in ({}, {"GITHUB_ACTIONS": "false"}, {"RAILWAY_PROJECT_ID": "p"}):
        os.environ.clear(); os.environ.update(env)
        assert run.main(["--targets", "x", "--out", "y"]) == 2
        try:
            run.require_runner()
            assert False
        except run.NotOnRunner:
            pass


def test_railway_passes_gate_in_run_py(tmp_path):
    os.environ.clear(); os.environ.update(RW)
    run.require_runner()
    os.environ.clear(); os.environ.update(GH)
    run.require_runner()


def test_mode_b_github_only():
    assert S.mode_b({**GH, "GITHUB_EVENT_NAME": "workflow_dispatch"})[0] == "ok"
    assert S.mode_b({**RW, "GITHUB_EVENT_NAME": "workflow_dispatch"})[0] == ""
    assert S.mode_b({})[0] == ""


def test_hard_cap_railway_needs_claim():
    now = datetime.now(UTC)
    cron = railway_run.derive_slot({}, now)
    env = {**RW, "SLOT_CRON": cron}
    assert S.hard_cap(env, 450) == 0
    assert S.hard_cap({**env, "SLOT_OK": S.slot_key(env, now)}, 9999) == S.A_RUN
    assert S.hard_cap({}, 450) == 0
    assert S.hard_cap({**GH, "GITHUB_EVENT_NAME": "schedule"}, 9999) == S.A_RUN  # github unchanged


def _runner(runs):
    def r(args):
        return 0, json.dumps({"total_count": len(runs), "workflow_runs": runs})
    return r


def _run(i, iso, ev="schedule"):
    return {"id": i, "created_at": iso, "event": ev}


def test_claim_r_first_then_taken(tmp_path):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, unread = S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml", "railway")
    assert got == "2026-12-05T03:15Z" and not unread
    got2, why2, _ = S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml", "railway")
    assert got2 == "" and "taken by railway" in why2


def test_claim_r_github_took_slot_no_double(tmp_path):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, unread = S.claim_r(env, now, tmp_path, _runner([_run(7, "2026-12-05T03:16:00Z")]), "o/r", "a.yml", "railway")
    assert got == "" and "taken by github 7" in why and not unread


def test_claim_r_day_cap_six_across_both(tmp_path):
    now = datetime(2026, 12, 5, 11, 20, tzinfo=UTC)   # KST 20:20 of 12-05
    env = {**RW, "SLOT_CRON": "15 11 * * *"}
    five = [_run(i, f"2026-12-05T0{i}:15:00Z") for i in range(1, 6)]  # 5 github runs earlier today (KST day starts 12-04 15:00Z)
    five = [_run(i, f"2026-12-05T0{i}:15:00Z") for i in range(0, 5)]
    got, why, _ = S.claim_r(env, now, tmp_path, _runner(five), "o/r", "a.yml", "railway")
    assert got != ""                                   # 5 + 0 < 6 -> allowed (6th)
    got2, why2, _ = S.claim_r({**env, "SLOT_CRON": "15 7 * * *"}, datetime(2026, 12, 5, 7, 20, tzinfo=UTC),
                              tmp_path, _runner(five), "o/r", "a.yml", "railway")
    assert got2 == "" and "day full" in why2           # 5 github + 1 railway = 6 -> no more


def test_claim_r_unread_and_not_railway(tmp_path):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, unread = S.claim_r(env, now, tmp_path, lambda a: (1, ""), "o/r", "a.yml", "railway")
    assert got == "" and unread
    assert not (tmp_path / S.CLAIMS).exists()          # unread -> nothing claimed
    assert S.claim_r({**GH, "SLOT_CRON": "15 3 * * *"}, now, tmp_path, _runner([]), "o/r", "a.yml", "railway")[0] == ""
    (tmp_path / S.CLAIMS).write_text("not json")
    assert S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml", "railway")[2] is True   # broken file -> unread, not reset


def test_claim_r_late_slot_skips(tmp_path):
    now = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)      # 7:15 slot is 45min old -> ok ; 3:15 slot is >2h late
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, _ = S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml", "railway")
    assert got == "" and "late" in why


def test_railway_run_outside_and_no_volume(monkeypatch, tmp_path):
    assert railway_run.main(env={}) == 2
    assert railway_run.main(env=dict(RW)) == 2                         # no volume
    assert railway_run.main(env={**RW, "RAILWAY_VOLUME_MOUNT_PATH": str(tmp_path / "none")}) == 2
    assert railway_run.main(env={**RW, "RAILWAY_VOLUME_MOUNT_PATH": str(tmp_path), "GITHUB_REPO": "o/r"}) == 2   # no token


class FakeHub:
    """Stand-in for the GitHub API (no network): serves data/ files and keeps branch r in memory."""

    def __init__(self, turn=b"railway\n", fail_upload=False):
        self.files = {"q.json": b'{"v":1,"k":[["a",1,1.0]]}', "f.json": b'{"k":[]}'}
        if turn is not None:
            self.files["where.txt"] = turn
        self.blobs, self.trees, self.commits, self.ref, self.fail = {}, {}, {}, None, fail_upload

    def __call__(self, method, path, body=None, raw=False):
        if "/contents/data/" in path:
            name = path.split("/contents/data/")[1].split("?")[0]
            return (200, self.files[name]) if name in self.files else (404, None)
        if self.fail and method == "POST":
            return 500, None
        if path.endswith("/git/ref/heads/r"):
            return (200, {"object": {"sha": self.ref}}) if self.ref else (404, None)
        if "/git/trees/" in path and method == "GET":
            sha = path.split("/git/trees/")[1].split("?")[0]
            return 200, {"tree": self.trees[self.commits[sha]], "truncated": False}
        if path.endswith("/git/blobs"):
            sha = f"b{len(self.blobs)}"
            self.blobs[sha] = base64.b64decode(body["content"])
            return 201, {"sha": sha}
        if path.endswith("/git/trees"):
            sha = f"t{len(self.trees)}"
            self.trees[sha] = [dict(e) for e in body["tree"]]
            return 201, {"sha": sha}
        if path.endswith("/git/commits"):
            assert body["parents"] == [] and body["message"] == "update"
            sha = f"c{len(self.commits)}"
            self.commits[sha] = body["tree"]
            return 201, {"sha": sha}
        if path.endswith("/git/refs/heads/r") or path.endswith("/git/refs"):
            self.ref = body["sha"]
            return 200, {"object": {"sha": body["sha"]}}
        return 404, None

    def branch(self):
        if not self.ref:
            return {}
        return {e["path"]: gzip.decompress(self.blobs[e["sha"]]) for e in self.trees[self.commits[self.ref]]}


def _env_rw(tmp_path):
    return {**RW, "RAILWAY_VOLUME_MOUNT_PATH": str(tmp_path), "RAILWAY_DEPLOYMENT_ID": "d1",
            "RAILWAY_GIT_REPO_OWNER": "o", "RAILWAY_GIT_REPO_NAME": "r"}


LINE = '{"키워드": "a", "성공": true}\n'


def _fake_scan(calls):
    def fake_run_main(argv):
        calls.append(argv)
        Path(argv[argv.index("--out") + 1]).write_bytes(LINE.encode("utf-8"))
        return 0
    return fake_run_main


def test_railway_run_end_to_end_fake(tmp_path, monkeypatch):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env, hub, calls = _env_rw(tmp_path), FakeHub(), []
    monkeypatch.setattr(railway_run.run, "main", _fake_scan(calls))
    monkeypatch.setattr(os, "environ", env)
    rc = railway_run.main(env=env, now=now, runner=_runner([]), call=hub)
    assert rc == 0 and len(calls) == 1 and "--max" in calls[0]
    assert (tmp_path / "st" / S.PREV).exists()
    assert json.loads((tmp_path / "st" / S.PREV).read_text())["id"] == "d1"
    rid = railway_run.run_id(now)
    assert rid.isdigit() and int(rid) > 47472883802 * 10
    assert hub.branch() == {f"r/{rid}/칸수집.jsonl.gz": LINE.encode("utf-8")}
    assert (tmp_path / "data" / "q.json").read_bytes() == hub.files["q.json"]
    assert not list((tmp_path / "outbox").iterdir())
    assert railway_run.main(env=env, now=now, runner=_runner([]), call=hub) == 0 and len(calls) == 1


def test_railway_rests_unless_switch_says_railway(tmp_path, monkeypatch):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    calls = []
    monkeypatch.setattr(railway_run.run, "main", _fake_scan(calls))
    for i, (turn, rc) in enumerate(((None, 0), (b"github", 0), (b"elsewhere", 1))):
        env = _env_rw(tmp_path / str(i))
        Path(env["RAILWAY_VOLUME_MOUNT_PATH"]).mkdir()
        monkeypatch.setattr(os, "environ", env)
        assert railway_run.main(env=env, now=now, runner=_runner([]), call=FakeHub(turn)) == rc
    assert calls == []


def test_upload_failure_keeps_result_and_retries(tmp_path, monkeypatch):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env, calls = _env_rw(tmp_path), []
    monkeypatch.setattr(railway_run.run, "main", _fake_scan(calls))
    monkeypatch.setattr(os, "environ", env)
    hub = FakeHub(fail_upload=True)
    assert railway_run.main(env=env, now=now, runner=_runner([]), call=hub) == 1
    assert len(list((tmp_path / "outbox").glob("*.jsonl.gz"))) == 1 and hub.branch() == {}
    hub.fail = False
    later = datetime(2026, 12, 5, 7, 20, tzinfo=UTC)
    env["SLOT_CRON"] = ""
    assert railway_run.main(env=env, now=later, runner=_runner([]), call=hub) == 0
    assert sorted(hub.branch()) == [f"r/{railway_run.run_id(now)}/칸수집.jsonl.gz"]   # kept result went up at the next run start
    assert not list((tmp_path / "outbox").glob("*.jsonl.gz"))


def test_upload_keeps_newest_24(tmp_path):
    hub = FakeHub()
    for i in range(30):
        assert railway_run.upload(hub, "o/r", {str(railway_run.BASE_ID + i): gzip.compress(b"x")})
    got = sorted(int(p.split("/")[1]) for p in hub.branch())
    assert got == list(range(railway_run.BASE_ID + 6, railway_run.BASE_ID + 30))


def test_data_unread_stops_before_any_request(tmp_path, monkeypatch):
    env, calls = _env_rw(tmp_path), []
    monkeypatch.setattr(railway_run.run, "main", _fake_scan(calls))
    hub = FakeHub()
    del hub.files["q.json"]
    assert railway_run.main(env=env, runner=_runner([]), call=hub) == 1 and calls == []


def test_switch_values_and_github_claim_rests(tmp_path):
    assert S.where("") == "github" and S.where(" Railway\n") == "railway" and S.where("x") == ""
    assert S.local_turn(tmp_path) == "github"
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / S.WHERE).write_text("railway", encoding="utf-8")
    assert S.local_turn(tmp_path) == "railway"
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**GH, "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1", "SLOT_CRON": "15 3 * * *", "GITHUB_RUN_ID": "5"}
    runs = _runner([_run(5, "2026-12-05T03:16:00Z")])
    assert S.claim_a(env, now, runs, "o/r", "a.yml", "github")[0] == "2026-12-05T03:15Z"
    got, why, unread = S.claim_a(env, now, runs, "o/r", "a.yml", "railway")
    assert got == "" and "turn railway" in why and not unread
    assert S.claim_a(env, now, runs, "o/r", "a.yml", "")[2] is True
    assert S.claim_r({**RW, "SLOT_CRON": "15 3 * * *"}, now, tmp_path, _runner([]), "o/r", "a.yml")[0] == ""


def test_redeploy_only_on_code_not_data():
    cfg = json.loads((Path(railway_run.__file__).parent / "railway.json").read_text(encoding="utf-8"))
    pats = cfg["build"]["watchPatterns"]
    assert not any("data" in p or p.endswith((".json", ".txt")) and p not in ("railway.json", "requirements.txt") for p in pats)
    assert cfg["deploy"]["startCommand"] == "python railway_run.py"
