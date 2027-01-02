"""vinca.yaml as the tools read it: selectors, `extends` and the package lists."""

import pytest

from vinca_config import evaluate_selectors, get_conda_subdir, read_vinca_yaml


def test_selectors():
    data = {"host": [{"if": "unix", "then": ["a", "b"], "else": "c"}, {"if": "win and x86_64", "then": "d"}, "e"]}

    assert evaluate_selectors(data, "osx-arm64") == {"host": ["a", "b", "e"]}
    assert evaluate_selectors(data, "win-64") == {"host": ["c", "d", "e"]}
    # unknown variables and invalid expressions are false
    assert evaluate_selectors([{"if": "foo", "then": 1, "else": 2}, {"if": "not (", "then": 3}], "linux-64") == [2]


@pytest.mark.parametrize("system, machine, subdir", [
    ("linux", "aarch64", "linux-aarch64"), ("linux", "x86_64", "linux-64"),
    ("darwin", "arm64", "osx-arm64"), ("darwin", "x86_64", "osx-64"), ("win32", "AMD64", "win-64"),
])
def test_conda_subdir(monkeypatch, system, machine, subdir):
    monkeypatch.setattr("sys.platform", system)
    monkeypatch.setattr("platform.machine", lambda: machine)
    assert get_conda_subdir() == subdir
    assert get_conda_subdir("linux-64") == "linux-64"


@pytest.fixture
def config(tmp_path):
    shared, distro = tmp_path / "shared", tmp_path / "distros" / "humble"
    shared.mkdir()
    distro.mkdir(parents=True)
    (shared / "vinca.yaml").write_text("""\
package_name_mode: new
mutex_package:
  name: ros2-distro-mutex
  run_constraints: [libboost 1.90.*, pcl 1.15.*]
packages_select_by_deps:
  - desktop
  - if: win
    then: [win_only]
packages_exclude: [broken]
""")
    (shared / "pkg_additional_info.yaml").write_text("demo:\n  additional_cmake_args: -DFOO=ON\n")
    (distro / "vinca.yaml").write_text("""\
extends: ../../shared/vinca.yaml
ros_distro: humble
rosdistro_snapshot: rosdistro_snapshot.yaml
mutex_package:
  version: 0.10.0
  run_constraints: [pcl 1.16.*, krb5 1.22.*]
packages_select_by_deps: [extra, some-package]
packages_skip: [desktop, some_package]
""")
    (distro / "pkg_additional_info.yaml").write_text("demo:\n  build_number: 3\n")
    return distro / "vinca.yaml"


def test_layers(config):
    conf = read_vinca_yaml(config, "linux-64")

    assert conf["packages_select_by_deps"] == ["extra"]  # without the skipped ones, dashes or underscores
    assert read_vinca_yaml(config, "win-64")["packages_select_by_deps"] == ["win_only", "extra"]
    assert conf["packages_exclude"] == ["broken"]
    assert conf["package_name_mode"] == "new" and "extends" not in conf
    assert conf["mutex_package"] == {
        "name": "ros2-distro-mutex", "version": "0.10.0",
        "run_constraints": ["libboost 1.90.*", "pcl 1.16.*", "krb5 1.22.*"],
    }
    assert conf["_pkg_additional_info"]["demo"] == {"additional_cmake_args": "-DFOO=ON", "build_number": 3}
    assert conf["rosdistro_snapshot"] == str(config.parent.resolve() / "rosdistro_snapshot.yaml")


def test_extends_cycle_is_rejected(tmp_path):
    (tmp_path / "a.yaml").write_text("extends: b.yaml\n")
    (tmp_path / "b.yaml").write_text("extends: a.yaml\n")
    with pytest.raises(ValueError, match="extends itself"):
        read_vinca_yaml(tmp_path / "a.yaml", "linux-64")
