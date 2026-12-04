import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import slot as S
import run

UTC = timezone.utc
GH_SCHED = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1", "SLOT_CRON": "15 3 * * *"}


def test_github_runner_passes_gate():
    os.environ.clear(); os.environ.update({"GITHUB_ACTIONS": "true"})
    run.require_runner()


def test_anywhere_else_stops():
    for env in ({}, {"GITHUB_ACTIONS": "false"}):
        os.environ.clear(); os.environ.update(env)
        assert run.main(["--targets", "x", "--out", "y"]) == 2
        try:
            run.require_runner()
            assert False
        except run.NotOnRunner:
            pass


def test_github_slot_and_caps_unchanged():
    now = datetime(2026, 12, 5, 3, 20, tzinfo=UTC)
    assert S.mode_a(GH_SCHED, now)[0] == "ok"
    assert S.mode_a({**GH_SCHED, "GITHUB_EVENT_NAME": "push"}, now)[0] == ""
    assert S.mode_a({**GH_SCHED, "GITHUB_RUN_ATTEMPT": "2"}, now)[0] == ""
    assert S.mode_a({}, now)[0] == ""
    assert S.hard_cap(GH_SCHED, 9999) == S.A_RUN == 450
    assert S.hard_cap({}, 450) == 0
    assert S.mode_b({"GITHUB_EVENT_NAME": "workflow_dispatch"})[0] == "ok"
    assert S.mode_b({})[0] == ""
    assert S.SLOTS == ("15 15 * * *", "15 19 * * *", "15 23 * * *", "15 3 * * *", "15 7 * * *", "15 11 * * *")
