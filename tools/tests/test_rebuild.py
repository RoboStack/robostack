"""Tests for planning the rebuild after a pinning change."""

import pytest

import maintenance
from rebuild import changed_pins, plan

OLD = """\
libboost_devel:
  - '1.88'
pcl:
  - 1.15
eigen:
  - 3.4
foo:
  - 1.2   # [linux]
zip_keys:
  - [a, b]
pin_run_as_build:
  eigen:
    max_pin: x.x
"""


@pytest.mark.parametrize(
    ("before", "after", "changed"),
    [
        ("'1.88'", "'1.90'", {"libboost-devel": (["1.88"], ["1.90"])}),
        ("pcl:", "libprotobuf:\n  - 7.35\npcl:", {"libprotobuf": ([], ["7.35"])}),
        ("x.x", "x", {"eigen": (["run max_pin: x.x"], ["run max_pin: x"])}),
        # only the selector changes
        ("[linux]", "[unix]", {"foo": (["none [osx-64, osx-arm64]"], ["1.2 [osx-64, osx-arm64]"])}),
        # only the formatting does
        ("'1.88'", '"1.88"', {}),
        ("[linux]", "[linux and not win]", {}),
        ("  - 1.2   # [linux]", "  - 1.2   # [linux and x86_64]\n  - 1.2   # [linux and aarch64]", {}),
        ("[a, b]", "[a, c]", {}),
    ],
)
def test_changed_pins(before, after, changed):
    assert OLD.count(before) == 1
    assert changed_pins(OLD, OLD.replace(before, after)) == changed


@pytest.mark.parametrize(("before", "after"), [("[linux]", "[unix]"), ("x.x", "x")])
def test_plan_rebuild_includes_selector_and_run_pin_changes(tmp_path, monkeypatch, before, after):
    monkeypatch.setattr(maintenance.rs, "DISTROS", tmp_path)
    monkeypatch.setattr(maintenance.rs, "prepare", lambda distro: tmp_path)
    requirements = {"a": {"host": ["foo", "eigen"]}, "b": {"run": ["ros2-a"]}, "c": {"host": ["pcl"]}}
    monkeypatch.setattr(maintenance.rs, "vinca_requirements", lambda work: (requirements, "ros2"))
    (tmp_path / "lyrical").mkdir()
    (tmp_path / "lyrical" / "conda_build_config.yaml").write_text(OLD.replace(before, after))

    packages, _, changed = maintenance.plan_rebuild("lyrical", OLD)

    assert set(packages) == {"a", "b"}
    assert "none" not in maintenance.pin_report(changed, packages)[2].split("→")[1]


REQUIREMENTS = {
    "uses_boost": {
        "build": ["cmake"],
        "host": ["libboost-devel", "ros2-base"],
        "run": [],
    },
    "base": {"build": [], "host": ["eigen"], "run": []},
    "middle": {"build": [], "host": ["ros2-uses-boost"], "run": []},
    "top": {"build": [], "host": [], "run": [{"if": "linux", "then": ["ros2-middle"]}]},
    "unrelated": {"build": [], "host": ["ros2-base", "pcl"], "run": []},
}


def test_plan_rebuilds_direct_users_and_their_dependents():
    result = plan(REQUIREMENTS, ["libboost_devel"], "ros2")

    assert result == {
        "uses_boost": "uses libboost-devel",
        "middle": "depends on uses_boost",
        "top": "depends on middle",
    }


def test_plan_without_changes_rebuilds_nothing():
    assert plan(REQUIREMENTS, [], "ros2") == {}


def test_plan_follows_the_package_prefix():
    requirements = {
        "a": {"host": ["libfoo"]},
        "b": {"run": ["ros-humble-a"]},
    }

    assert plan(requirements, ["libfoo"], "ros-humble") == {
        "a": "uses libfoo",
        "b": "depends on a",
    }
