"""The shell with fake processes and no window (`--headless`): keeping the hub running, and what the tray says.

    cargo build --locked            (in desktop/src-tauri)
    python -m pytest -q desktop/tests/test_shell.py -n 8          (about a minute; the tests are independent)
"""
import json
import socket
import time

import pytest

import shell

pytestmark = pytest.mark.skipif(not shell.EXE.exists(), reason="build the app first: cargo build --locked")
GOOD = {"tray": "good", "view": "hub"}


def test_starts_in_order_and_stops_nats_last(start):
    app = start()
    app.wait_state(**GOOD, line="Chạy tốt")
    order = [e["id"] for e in app.events if e["event"] == "spawned"]
    assert order[0] == "nats" and sorted(order[1:]) == ["registry", "router", "worker"]
    assert app.state["menu"] == ["Chạy tốt", "Mở AI Hub", "Mời máy…", "Máy này", "Khởi động lại",
                                 "Chạy cùng máy tính", "Mở thư mục nhật ký", "Thoát"]
    assert app.quit() == 0
    app.wait(lambda e: e["event"] == "end")
    ended = [(e["id"], e["code"]) for e in app.events if e["event"] == "exited"]
    assert ended[-1][0] == "nats" and dict(ended[:3]) == {"registry": 0, "router": 0, "worker": 0}
    log = (app.folder / "logs" / "router.log").read_text(encoding="utf-8")
    assert "hello from router tiếng Việt" in log and "@aihub" not in log


def test_the_users_environment_does_not_reach_the_hub(start):
    foreign = {"PYTHONPATH": "x", "PYTHONHOME": "x", "AI_HUB_URL": "nats://elsewhere", "AI_ROUTER_KEY_FILE": "x",
               "LLAMA_ARG_MODEL": "x", "HF_TOKEN": "secret"}
    app = start(env=foreign)
    app.wait_state(**GOOD)
    env = json.loads((app.folder / "worker.env").read_text())
    upper = {name.upper() for name in env}
    assert not upper & (set(foreign) - {"PYTHONPATH"}) and "PYTHONPATH" not in upper
    assert env["AI_HUB_DIR"] == str(app.folder) and env["AI_HUB_LAN"] == "0"


@pytest.mark.parametrize("which", ["reported"] if shell.WINDOWS else ["reported", "command"])
def test_router_killed_once(start, which):
    """On a Mac the process that the app reports is a guard, and the router itself is its child: either can be killed."""
    app = start(plan={"router": "child"})
    app.wait_state(**GOOD)
    child = int((app.folder / "router.child").read_text())
    others = [app.pid(n) for n in ("nats", "registry", "worker")]
    t0 = time.monotonic()
    shell.kill(app.pid("router") if which == "reported" else app.marks("router")[0][3])
    app.wait_state(view="restarting", tray="good", line="Đang mở lại: router")
    app.wait_state(**GOOD)
    assert time.monotonic() - t0 < 10
    assert shell.gone([child]) == []  # what the dead router had started
    assert all(shell.alive(pid) for pid in others)


def test_app_killed(start):
    app = start(plan={"worker": "child", "nats": "child"})
    app.wait_state(**GOOD)
    pids = [app.pid(n) for n in ("nats", "registry", "router", "worker")]
    pids += [int((app.folder / f"{n}.child").read_text()) for n in ("nats", "worker")]
    app.process.kill()
    assert shell.gone(pids, 5) == []
    again = start(port=app.port)  # the same ports and folder, at once
    again.wait_state(**GOOD)


def test_a_part_that_keeps_ending(start):
    app = start(plan={"router": "crash"})
    app.wait(lambda e: e["event"] == "exited" and e["id"] == "router")
    first = app.events[-1]["at"]
    app.wait_state(15, tray="attention")
    assert app.state["line"] == "Cần chú ý: router" == app.state["menu"][0]
    assert app.state["at"] - first <= 15
    app.wait(lambda e: e["event"] == "exited" and len(app.marks("router")) >= 5, 40)
    at = [t for t, _, what, _ in app.marks("router") if what == "start"]
    waits = [b - a for a, b in zip(at, at[1:])]
    assert all(want <= got < want + 2 for want, got in zip([2, 4, 8, 16], waits)), waits
    (app.folder / "router.txt").write_text("")  # mended: it is still being tried
    app.command("restart")
    app.wait_state(**GOOD)


def test_a_part_that_never_gets_ready(start):
    app = start(plan={"nats": "mute"})  # its port never opens
    t0 = app.wait(lambda e: e["event"] == "spawned")["at"]
    app.wait_state(20, tray="attention", line="Cần chú ý: nats")  # not the three that wait for it
    assert 14 < app.state["at"] - t0 < 16.5
    assert app.state["view"] == "starting"


def test_code_78_is_not_tried_again(start):
    app = start(plan={"worker": "misconfigured"})
    app.wait_state(tray="attention", line="Cần chú ý: worker (cấu hình sai, xem nhật ký)")
    if app.state["view"] != "hub":  # the rest goes on
        app.wait_state(tray="attention", view="hub")
    time.sleep(5)
    assert len(app.marks("worker")) == 1


def test_code_79_changes_the_role(start):
    app = start(plan={"registry": "changed"})
    app.wait_state(role="worker", tray="good", line="Đã nối với hub")
    marks = app.marks()
    assert [(part, what) for _, part, what, _ in marks[-1:]] == [("worker", "start")]
    stops = {part for _, part, what, _ in marks if what == "end"}
    assert stops == {"router", "worker"}
    assert "Mời máy…" not in app.state["menu"]
    ended = [e["id"] for e in app.events if e["event"] == "exited"]
    assert ended[0] == "registry" and ended[-1] == "nats"


def test_code_79_from_the_worker(start):
    app = start(plan={"worker": "changed"})  # it leaves with 79 after ready, and status then says "worker"
    app.wait_state(role="worker", tray="good")
    ended = [e["id"] for e in app.events if e["event"] == "exited"]
    assert ended[0] == "worker" and ended[-1] == "nats" and len(ended) == 4
    assert app.asked() == ["status", "check-host", "status"]
    # a member that moved to another host: the same role, started again at once
    (app.folder / "worker.txt").write_text("changed")
    t0 = time.monotonic()
    app.command("restart")
    app.wait(lambda e: e["event"] == "exited" and e["code"] == 79)
    app.wait_state(role="worker", tray="good")
    assert time.monotonic() - t0 < 6


def test_a_host_that_was_replaced_while_off_starts_as_a_member(start):
    app = start(plan={"newer": ""})
    app.wait_state(role="worker", tray="good")
    assert app.asked() == ["status", "check-host"]
    assert {m[1] for m in app.marks()} == {"worker"}  # NATS never ran


def test_a_failed_check_does_not_keep_the_hub_down(start):
    app = start(plan={"check": ""})
    app.wait_state(**GOOD, role="host")
    assert app.asked() == ["status", "check-host"]


def test_promote_restarts_as_the_host(start):
    app = start("worker")
    app.wait_state(tray="good", role="worker")
    app.command("promote")
    app.command("promote")  # once is enough
    app.command("restart")  # must wait: the files are being changed
    app.wait(lambda e: e["event"] == "promoted" and e["epoch"] == 2)
    assert app.asked() == ["status", "promote"]
    app.wait_state(**GOOD, role="host")


def test_a_refused_promote_changes_nothing(start):
    app = start("worker", plan={"no-backup": ""})
    app.wait_state(tray="good", role="worker")
    app.command("promote")
    app.wait(lambda e: e["event"] == "not promoted" and "no_backup" in e["text"])
    time.sleep(1)
    assert app.asked() == ["status", "promote"] and len(app.marks("worker")) == 1


def test_code_79_without_a_change_does_not_spin(start):
    app = start(plan={"registry": "same-role"})
    time.sleep(12)
    assert 2 <= len(app.marks("registry")) <= 6


def test_a_part_that_does_not_stop_is_ended(start):
    app = start(plan={"worker": "deaf child busy"})
    app.wait_state(**GOOD, jobs=[{"id": "1", "model": "qwen3"}])
    child = int((app.folder / "worker.child").read_text())
    t0 = time.monotonic()
    assert app.quit() == 0
    assert 2.5 < time.monotonic() - t0 < 8  # stop_seconds 1, and 2 to exit
    assert shell.gone([child], 1) == []


@pytest.mark.parametrize("offset, name", [(0, "NATS"), (1, "router"), (2, "pairing")])
def test_a_port_taken_before_the_start(start, offset, name):
    port = shell.free_ports()
    with socket.create_server(("127.0.0.1", port + offset)):
        app = start(port=port)
        app.wait_state(tray="stopped", view="error")
        assert f"cổng {port + offset} đang do chương trình python" in app.state["error"].lower()  # "Python" on a Mac
        assert app.process.wait(5) == 1
        assert app.marks() == []  # nothing was started


def test_the_routers_port_taken_while_it_was_down(start):
    app = start()
    app.wait_state(**GOOD)
    shell.kill(app.pid("router"))
    app.wait(lambda e: e["event"] == "exited")
    with socket.create_server(("127.0.0.1", app.port + 1)):
        app.wait_state(tray="attention", view="error")
        assert f"router (cổng {app.port + 1} đang do chương trình python" in app.state["line"].lower()
    app.command("restart")  # "Thử lại"
    app.wait_state(**GOOD)


def test_a_new_host_is_made_and_a_member_paired(start):
    host = start("host", known=False, state="a")
    member = start("worker", known=False, state="b")
    refused = start("worker", known=False, state="c")
    member.process.stdin.write(b'{"code": "GOOD", "host": "127.0.0.1", "port": 5}\n')
    refused.process.stdin.write(b'{"code": "BAD"}\n')
    member.process.stdin.flush(), refused.process.stdin.flush()
    host.wait_state(**GOOD)
    member.wait_state(tray="good", role="worker")
    asked = (host.folder / "asked.txt").read_text().splitlines()
    assert host.asked() == ["status", "init", "status"]
    assert json.loads(asked[1].split(None, 1)[1])["port"] == host.port
    asked = json.loads((member.folder / "asked.txt").read_text().splitlines()[1].split(None, 1)[1])
    assert asked["code"] == "GOOD" and asked["models_dir"]
    refused.wait_state(view="error", error="wrong code (pair: refused)")
    assert refused.process.wait(5) == 1
    member.command("stop")  # stdin goes on being read for commands
    assert member.process.wait(10) == 0
    for app in (member, refused):
        assert not any("GOOD" in f.read_text(encoding="utf-8") for f in (app.folder / "logs").glob("*"))
