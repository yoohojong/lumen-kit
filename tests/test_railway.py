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
    got, why, unread = S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml")
    assert got == "2026-12-05T03:15Z" and not unread
    got2, why2, _ = S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml")
    assert got2 == "" and "taken by railway" in why2


def test_claim_r_github_took_slot_no_double(tmp_path):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, unread = S.claim_r(env, now, tmp_path, _runner([_run(7, "2026-12-05T03:16:00Z")]), "o/r", "a.yml")
    assert got == "" and "taken by github 7" in why and not unread


def test_claim_r_day_cap_six_across_both(tmp_path):
    now = datetime(2026, 12, 5, 11, 20, tzinfo=UTC)   # KST 20:20 of 12-05
    env = {**RW, "SLOT_CRON": "15 11 * * *"}
    five = [_run(i, f"2026-12-05T0{i}:15:00Z") for i in range(1, 6)]  # 5 github runs earlier today (KST day starts 12-04 15:00Z)
    five = [_run(i, f"2026-12-05T0{i}:15:00Z") for i in range(0, 5)]
    got, why, _ = S.claim_r(env, now, tmp_path, _runner(five), "o/r", "a.yml")
    assert got != ""                                   # 5 + 0 < 6 -> allowed (6th)
    got2, why2, _ = S.claim_r({**env, "SLOT_CRON": "15 7 * * *"}, datetime(2026, 12, 5, 7, 20, tzinfo=UTC),
                              tmp_path, _runner(five), "o/r", "a.yml")
    assert got2 == "" and "day full" in why2           # 5 github + 1 railway = 6 -> no more


def test_claim_r_unread_and_not_railway(tmp_path):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, unread = S.claim_r(env, now, tmp_path, lambda a: (1, ""), "o/r", "a.yml")
    assert got == "" and unread
    assert not (tmp_path / S.CLAIMS).exists()          # unread -> nothing claimed
    assert S.claim_r({**GH, "SLOT_CRON": "15 3 * * *"}, now, tmp_path, _runner([]), "o/r", "a.yml")[0] == ""
    (tmp_path / S.CLAIMS).write_text("not json")
    assert S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml")[2] is True   # broken file -> unread, not reset


def test_claim_r_late_slot_skips(tmp_path):
    now = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)      # 7:15 slot is 45min old -> ok ; 3:15 slot is >2h late
    env = {**RW, "SLOT_CRON": "15 3 * * *"}
    got, why, _ = S.claim_r(env, now, tmp_path, _runner([]), "o/r", "a.yml")
    assert got == "" and "late" in why


def test_railway_run_outside_and_no_volume(monkeypatch, tmp_path):
    assert railway_run.main(env={}) == 2
    assert railway_run.main(env=dict(RW)) == 2                         # no volume
    assert railway_run.main(env={**RW, "RAILWAY_VOLUME_MOUNT_PATH": str(tmp_path / "none")}) == 2


def test_railway_run_end_to_end_fake(tmp_path, monkeypatch):
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    env = {**RW, "RAILWAY_VOLUME_MOUNT_PATH": str(tmp_path), "RAILWAY_DEPLOYMENT_ID": "d1"}
    calls = []

    def fake_run_main(argv):
        calls.append(argv)
        Path(argv[argv.index("--out") + 1]).write_text("", encoding="utf-8")
        return 0
    monkeypatch.setattr(railway_run.run, "main", fake_run_main)
    monkeypatch.setattr(os, "environ", env)   # S.* read os.environ via pick.gate
    rc = railway_run.main(env=env, now=now, runner=_runner([]))
    assert rc == 0 and len(calls) == 1 and "--max" in calls[0]
    assert (tmp_path / "st" / S.PREV).exists()                          # state kept on the volume
    assert json.loads((tmp_path / "st" / S.PREV).read_text())["id"] == "d1"
    # second call same slot -> skipped, no scan
    assert railway_run.main(env=env, now=now, runner=_runner([])) == 0 and len(calls) == 1
