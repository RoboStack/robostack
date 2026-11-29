"""dependency-report: the pinning overrides compared with conda-forge."""

import maintenance
import robostack as rs
from vinca import pinning

SHARED = """pinning_overrides:
  channel_sources: null
  # why lua is held
  lua:
    - 5.4
  # why openexr is held
  openexr:
    - '3.4'
  bar:
    - 2.0
  qt6_main:
    - 6.11
  libzenohc:
    - 1.10.1
"""
# conda-forge-pinning: "1" is the one the distribution is on, "2" the newest
CBC = {"1": "openexr:\n  - '3.5'\nbar:\n  - 2.0\nqt6_main:\n  - '6'\n",
       "2": "openexr:\n  - '3.5'\nbar:\n  - 2.1\nqt6_main:\n  - '6.11'\n"}


def _file(subdir, version, depends):
    return {"version": version, "attrs": {"subdir": subdir, "depends": depends}}


PACKAGES = {
    "lua": {"latest_version": "5.5.0"},
    "openexr": {"latest_version": "3.5.5"},
    "bar": {"latest_version": "2.0.3"},
    "pyqt6": {"latest_version": "6.12.0", "files": [_file("linux-64", "6.12.0", ["qt6-main 6.12.0.*", "sip >=6.17.3"]),
                                                    _file("linux-64", "6.11.0", ["qt6-main 6.11.2.*"])]},
    "libzenohc": {"latest_version": "1.10.2"},
    "libgz-transport": {"files": [_file(p, "15.2.0", ["libzenohc >=1.10.2,<1.10.3.0a0"])
                                  for p in ("linux-64", "osx-64", "osx-arm64", "win-64")]},
}


def _setup(monkeypatch, tmp_path, own="", packages=PACKAGES):
    (tmp_path / "pinning").mkdir()
    (tmp_path / "pinning" / "overrides.yaml").write_text(SHARED)
    (tmp_path / "pinning" / "conda_forge.yaml").write_text("conda_forge_pinning_version: '1'\nmigrations: []\n")
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "distro.yaml").write_text(own)
    monkeypatch.setattr(rs, "SHARED", tmp_path)
    monkeypatch.setattr(rs, "DISTROS", tmp_path)
    monkeypatch.setattr(pinning, "get_latest_pinning_distribution", lambda: ("2", "url"))
    monkeypatch.setattr(pinning, "download_pinning_package", lambda version, artifact_url=None: (CBC[version], {}))
    monkeypatch.setattr(maintenance, "conda_forge_package", lambda name, cache: packages.get(name))


def _row(lines, key):
    return next(line for line in lines if line.startswith(f"| `{key}` |"))


def test_override_report_rows(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    lines = maintenance.override_report("x")
    assert lines[0].startswith("Compared with conda-forge-pinning 1 (the one x is on")
    assert "conda-forge doesn't pin it; 5.5.0 is out | why lua is held |" in _row(lines, "lua")
    assert "behind: conda-forge pins 3.5, 3.5.5 is out | why openexr is held |" in _row(lines, "openexr")
    # equal to the distribution's pinning; the newest one moves on, which is noted
    assert "same as conda-forge: can be dropped (conda-forge-pinning 2: 2.1)" in _row(lines, "bar")
    assert "has to match another package, see below" in _row(lines, "qt6_main")
    assert not any("channel_sources" in line for line in lines)  # dropped (null)
    assert "- ⚠️ `qt6_main` `6.11`: conda-forge's newest pyqt6 (6.12.0) is built for qt6-main 6.12.0" in "\n".join(lines)
    assert "- ⚠️ `libzenohc` `1.10.1`: 1.10.2 is out, but libgz-transport has no build for it on linux-aarch64 yet: wait." \
        in lines


def test_override_report_distribution_overrides(monkeypatch, tmp_path):
    packages = dict(PACKAGES)
    packages["libgz-transport"] = {"files": [_file(p, "15.2.0", ["libzenohc >=1.10.2,<1.10.3.0a0"])
                                             for p in maintenance.GZ_TRANSPORT_PLATFORMS]}
    _setup(monkeypatch, tmp_path, own="pinning_overrides:\n  qt6_main: ['6.12.0']\n  lua: null\n", packages=packages)
    lines = maintenance.override_report("x")
    assert "`6.12.0` (distro.yaml)" in _row(lines, "qt6_main")
    assert not any(line.startswith("| `lua` |") for line in lines)  # dropped by the distribution
    assert "- ✅ `qt6_main` `6.12.0`: conda-forge's newest pyqt6 (6.12.0) is built for qt6-main 6.12.0" in lines
    assert "- ⚠️ `libzenohc` `1.10.1`: 1.10.2 is out; libgz-transport is built for it on all 5 platforms, so it can move." \
        in lines


def test_report_issue_body_shows_override_warnings():
    overrides = ["table", "- ✅ fine", "- ⚠️ move it"]
    body = maintenance.report_issue_body("x", {}, "", "", overrides)
    assert "\n- ⚠️ move it\n\n<details>\n<summary>Pinning overrides" in body
    assert "- ✅ fine" in body.split("<details>", 1)[1]
