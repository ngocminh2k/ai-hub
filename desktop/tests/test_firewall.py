"""firewall.ps1 over a double of Windows' own cmdlets. The step as the user meets it is in window_cases.py."""
import os

import pytest

import shell

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows only")


@pytest.fixture
def firewall(tmp_path):
    return shell.Firewall(tmp_path, tmp_path / "gói cài")


def test_makes_three_rules_and_takes_back_only_those(firewall):
    others = [firewall.rule(r"C:\other\python.exe", "Protocol=6", "Block", "AI Hub"),
              firewall.rule(firewall.python, "Protocol=6", group="mine"), "v2.33|Action=Block|Active=TRUE|Dir=In|"]
    # what Windows makes when its own question is closed: small letters, no group
    blocked = firewall.rule(firewall.python.lower(), "Protocol=6|Profile=Public", "Block", "")
    firewall.write(*others, blocked)
    for _ in range(2):  # again is the same
        done = firewall.change("add")
        assert done.returncode == 0, done.stdout + done.stderr
        assert firewall.read()[:3] == others
        made = [dict(part.split("=", 1) for part in line.split("|") if "=" in part) for line in firewall.read()[3:]]
        ports = [[p for p in line.split("|") if p.startswith("LPort")] for line in firewall.read()[3:]]
        assert ports == [["LPort=4222"], ["LPort=8131", "LPort=8132"], ["LPort=5353"]]
        assert [(r["App"], r["Protocol"]) for r in made] == [
            (firewall.nats, "6"), (firewall.python, "6"), (firewall.python, "17")]
        for line in firewall.read()[3:]:  # never the internet
            assert [p for p in line.split("|") if p.startswith("RA4")] == ["RA4=LocalSubnet", "RA4=100.64.0.0/10"]
    assert firewall.change("remove").returncode == 0
    assert firewall.read() == others


def test_a_step_that_fails_half_way_leaves_no_rule(firewall):
    firewall.answer.write_text("broken")
    assert firewall.change("add").returncode == 1
    assert firewall.read() == []
