"""Plan which packages a change of the conda_build_config.yaml pins has to rebuild
(`pixi run rs <distro> rebuild-plan <old conda_build_config.yaml>`).

A package is rebuilt when

* it uses a changed pin: one of its build or host requirements is a key of
  conda_build_config.yaml whose value changed on any platform (the variant it is built
  with changes), or whose pin_run_as_build entry did;
* or it depends, directly or transitively, on a package that is rebuilt (host or run
  requirement): ROS packages compile against each other's headers, so an ABI change
  propagates even to packages that don't depend on the changed library themselves.

Everything else keeps its published build, so instead of a full rebuild only these
packages get a new build number.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any, Iterable, Mapping

from check_dependency_compat import variant_values_of
from pinning import walk_requirements
from robostack import PLATFORMS, parse_yaml

# conda_build_config.yaml keys that are not variants of a dependency
_NOT_PINS = {"extend_keys", "ignore_version"}

# {normalized dependency name: (before, after)}
ChangedPins = dict[str, tuple[list[str], list[str]]]


def normalized(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def _run_pins(text: str) -> dict[str, list[str]]:
    """The pin_run_as_build entries: how tightly the run dependency is pinned."""
    entries = (parse_yaml(text) or {}).get("pin_run_as_build") or {}
    return {normalized(k): [f"run {n}: {v}" for n, v in sorted((e or {}).items())] for k, e in entries.items()}


def changed_pins(old: str, new: str) -> ChangedPins:
    """What changes between two conda_build_config.yaml contents: the values a dependency
    has on any platform (so also when only a ``# [selector]`` changes, but not when just
    the formatting does), and its pin_run_as_build entry."""
    by_change: dict[str, dict[tuple, list[str]]] = defaultdict(lambda: defaultdict(list))
    for platform in PLATFORMS:
        before, after = ({normalized(k): v for k, v in variant_values_of(text, platform).items() if k not in _NOT_PINS}
                         for text in (old, new))
        for name in set(before) | set(after):
            values = before.get(name) or [], after.get(name) or []
            if values[0] != values[1]:
                by_change[name][tuple(map(tuple, values))].append(platform)

    changed: ChangedPins = {}
    for name, changes in by_change.items():
        if len(changes) == 1 and len(next(iter(changes.values()))) == len(PLATFORMS):
            (before, after), = changes
            changed[name] = list(before), list(after)
        else:  # say where it changes
            changed[name] = tuple([f"{', '.join(values[side]) or 'none'} [{', '.join(platforms)}]"
                                   for values, platforms in changes.items()] for side in (0, 1))
    old_run, new_run = _run_pins(old), _run_pins(new)
    for name in set(old_run) | set(new_run):
        policy = old_run.get(name) or [], new_run.get(name) or []
        if policy[0] != policy[1]:
            values = changed.get(name, ([], []))
            changed[name] = values[0] + policy[0], values[1] + policy[1]
    return changed


def _names(requirements: Any) -> set[str]:
    names = set()
    for requirement in walk_requirements(requirements):
        if isinstance(requirement, str) and not requirement.startswith("${{"):
            names.add(normalized(requirement.split()[0]))
    return names


def plan(
    requirements: Mapping[str, Mapping[str, Any]],
    changed: Iterable[str],
    package_prefix: str,
) -> dict[str, str]:
    """Packages to rebuild, mapped to the reason.

    ``requirements`` maps each ROS package name to its ``build``/``host``/``run``
    requirements (as vinca generates them); ``package_prefix`` is the conda name
    prefix of the ROS packages (e.g. ``ros2``).
    """
    changed = {normalized(name) for name in changed}
    prefix = normalized(package_prefix) + "-"
    by_conda_suffix = {normalized(name): name for name in requirements}

    reasons: dict[str, str] = {}
    dependents: dict[str, set[str]] = defaultdict(set)
    for name, reqs in requirements.items():
        used = sorted((_names(reqs.get("build")) | _names(reqs.get("host"))) & changed)
        if used:
            reasons[name] = "uses " + ", ".join(used)
        for dependency in _names(reqs.get("host")) | _names(reqs.get("run")):
            if dependency.startswith(prefix):
                ros_name = by_conda_suffix.get(dependency[len(prefix) :])
                if ros_name and ros_name != name:
                    dependents[ros_name].add(name)

    queue = deque(sorted(reasons))
    while queue:
        name = queue.popleft()
        for dependent in sorted(dependents[name]):
            if dependent not in reasons:
                reasons[dependent] = f"depends on {name}"
                queue.append(dependent)
    return reasons
