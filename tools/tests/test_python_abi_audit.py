import pytest

import python_abi_audit as audit


def test_classify_by_package_content():
    assert audit.classify(["share/a/package.xml", "share/a/launch/__pycache__/x.cpython-314.pyc"], [])["content"] == "none"
    assert audit.classify(["lib/python3.14/site-packages/a/__init__.py"], [])["content"] == "pure"
    assert audit.classify(["lib/python/site-packages/a/__init__.py"], [])["content"] == "pure"
    assert audit.classify(["Lib/site-packages/a/__init__.py"], [])["content"] == "pure"
    assert audit.classify(["lib/a/_a.cpython-314-x86_64-linux-gnu.so"], [])["content"] == "native"
    assert audit.classify(["Lib/site-packages/a/_a.cp314-win_amd64.pyd"], [])["content"] == "native"
    assert audit.classify(["lib/liba_msgs__rosidl_generator_py.so"], [])["content"] == "native"
    assert audit.classify(["lib/a/node"], ["lib/a/node"])["content"] == "native"


def test_recipes_needing_python_reads_host(tmp_path):
    for name, host in (("ros2-a", "[{if: unix, then: [python]}, ros2-b]"),
                       ("ros2-b", "[\"python ${{ python_min }}.*\"]"),
                       ("ros-lyrical-a", "[python]")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "recipe.yaml").write_text(f"package: {{name: {name}}}\nrequirements:\n  host: {host}\n")
    assert audit.recipes_needing_python(tmp_path, "linux-64") == {"ros2-a": True, "ros2-b": False}
    assert audit.recipes_needing_python(tmp_path, "win-64") == {"ros2-a": False, "ros2-b": False}


@pytest.mark.parametrize(
    ("platform", "published", "status"),
    [
        ("linux-64", ["ros2-a", "ros2-other"], 0),
        ("win-64", ["ros2-a"], 1),  # has Python content, but python in host only on unix
        ("win-64", ["ros2-other"], 2),
        ("win-64", None, 2),  # the channel has no such platform
    ],
)
def test_audit_status(tmp_path, monkeypatch, capsys, platform, published, status):
    (tmp_path / "ros2-a").mkdir()
    (tmp_path / "ros2-a" / "recipe.yaml").write_text(
        "package: {name: ros2-a}\nrequirements:\n  host: [{if: unix, then: [python]}]\n")
    records = published and [{"name": n, "build_number": 1, "fn": f"{n}.conda", "url": "u"} for n in published]
    monkeypatch.setattr(audit, "channel_records", lambda *_: records)

    async def inspect(*_):
        return audit.classify(["Lib/site-packages/a.pyd"], [])

    monkeypatch.setattr(audit, "inspect", inspect)
    monkeypatch.setattr("sys.argv", ["audit", "--channel", "ch", "--platform", platform, "--recipes", str(tmp_path)])
    assert audit.main() == status
    if status == 2:
        assert "ch has no win-64 package" in capsys.readouterr().err


def test_newest_builds_takes_the_highest_build_number():
    def rec(fn, name, number, timestamp=0):
        return {"fn": fn, "name": name, "build_number": number, "timestamp": timestamp}

    records = [rec("a-1-h_30.conda", "ros2-a", 30), rec("a-1-h_29.conda", "ros2-a", 29, 9),
               rec("a-1-g_30.conda", "ros2-a", 30, 5), rec("x.conda", "ros-lyrical-a", 31)]
    assert {name: r["fn"] for name, r in audit.newest_builds(records).items()} == {"ros2-a": "a-1-g_30.conda"}
