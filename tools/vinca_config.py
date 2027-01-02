"""Read vinca.yaml for the tools as vinca does: the configurations it `extends` and the
selectors resolved. vinca reads the file itself to generate the recipes; patches, tests
and rosdep mappings, which only it uses, are left out here.
"""

from __future__ import annotations

import platform
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

import jinja2
from ruamel.yaml import YAML

_PLATFORM_BY_SYSTEM_AND_MACHINE = {
    ("linux", "aarch64"): "linux-aarch64",
    ("linux", "x86_64"): "linux-64",
    ("darwin", "arm64"): "osx-arm64",
}

# Systems whose non-x86_64 machines still build against the 64-bit subdir, either
# because the toolchain is universal or because the runner emulates it.
_DEFAULT_PLATFORM_BY_SYSTEM = {
    "darwin": "osx-64",
    "win32": "win-64",
}


def get_conda_subdir(selected_platform: str | None = None) -> str:
    """Return an explicit target platform or detect the host conda subdir."""
    if selected_platform:
        return selected_platform

    system = sys.platform
    if system.startswith("linux"):
        system = "linux"

    machine = platform.machine()
    subdir = _PLATFORM_BY_SYSTEM_AND_MACHINE.get(
        (system, machine)
    ) or _DEFAULT_PLATFORM_BY_SYSTEM.get(system)
    if subdir is None:
        raise RuntimeError(
            f"Unsupported platform: system={system!r}, machine={machine!r}"
        )
    return subdir


def platform_flags(platform: str | None) -> dict[str, bool | str]:
    """Return the boolean/os/arch flags defined by rattler-build."""
    if not platform:
        platform = ""
    os_part, *_rest = platform.split("-", maxsplit=1)
    arch = _rest[0] if _rest else ""

    flags: dict[str, bool | str] = {
        "target_platform": platform,
        # OS
        "linux": os_part == "linux",
        "osx": os_part == "osx",
        "win": os_part == "win",
        "emscripten": os_part == "emscripten",
        "wasi": os_part == "wasi",
        "freebsd": os_part == "freebsd",
        "zos": os_part == "zos",
        "unix": os_part in {"linux", "osx", "emscripten", "wasi", "freebsd", "zos"},
        # x86
        "x86": arch in {"32", "64"},
        "x86_64": arch in {"64"},
        # Arm
        "aarch64": arch in {"aarch64", "arm64"},
        "arm64": arch in {"aarch64", "arm64"},
        "armV6l": arch == "armv6l",
        "armV7l": arch == "armv7l",
        # Power / s390x
        "ppc64": arch == "ppc64",
        "ppc64le": arch == "ppc64le",
        "s390x": arch == "s390x",
        # RISC-V / WASM
        "riscv32": arch == "riscv32",
        "riscv64": arch == "riscv64",
        "wasm32": arch == "wasm32",
    }
    return flags


_ENV = jinja2.Environment()


def eval_condition(expr: str, ctx: Mapping[str, Any]) -> bool:
    """The selector expression's value; an invalid one is False."""
    try:
        return bool(_ENV.compile_expression(expr)(ctx))
    except Exception:  # noqa: BLE001
        return False


_STRICT_ENV = jinja2.Environment(undefined=jinja2.StrictUndefined)


def selector_flags(platform: str) -> dict[str, Any]:
    """platform_flags plus what only the ``# [selector]`` comments of conda-forge's
    pinning use: conda-build's aliases and ``os.environ`` (here just BUILD_PLATFORM, so
    that the result doesn't depend on the machine the tools run on)."""
    return {
        **platform_flags(platform),
        "linux64": platform == "linux-64",
        "win64": platform == "win-64",
        "win32": False,
        "os": SimpleNamespace(environ={"BUILD_PLATFORM": platform}),
    }


def selector_matches(selector: str, platform: str) -> bool:
    """Whether a ``# [selector]`` comment applies to the platform. Unlike eval_condition,
    a selector that can't be evaluated is an error."""
    try:
        return bool(_STRICT_ENV.compile_expression(selector, undefined_to_none=False)(selector_flags(platform)))
    except Exception as err:  # noqa: BLE001
        raise ValueError(f"Unsupported selector [{selector}]: {err}") from err


def evaluate_selectors(data: Any, target_platform: str) -> Any:
    """A copy of data with its `if` / `then` / `else` selectors resolved for the platform;
    a list chosen by a selector is spliced into the list the selector is in."""
    ctx = platform_flags(target_platform)

    def process(node: Any) -> Any | None:
        if isinstance(node, Mapping):
            if "if" in node and "then" in node:
                branch = "then" if eval_condition(str(node["if"]), ctx) else "else"
                return process(node[branch]) if branch in node else None
            return {k: new for k, v in node.items() if (new := process(v)) is not None}
        if isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
            out: list[Any] = []
            for item in node:
                new = process(item)
                if isinstance(new, list):
                    out.extend(new)
                elif new is not None:
                    out.append(new)
            return out
        return node

    return process(data)


def _load_yaml(path: Path, target_platform: str) -> Any:
    with path.open(encoding="utf-8") as stream:
        return evaluate_selectors(YAML().load(stream), target_platform)


def _names(items: Any) -> list[str]:
    """Package names of a (selector-resolved) package list, as written."""
    return [str(item) for item in items or [] if item is not None]


# paths in a configuration, relative to the file that sets them
_PATH_KEYS = ("patch_dir", "rosdistro_snapshot", "rosdistro_additional_recipes")

# package lists that a configuration adds to the ones of the configuration it extends
_LAYERED_LISTS = ("packages_select_by_deps", "packages_exclude", "packages_skip")


def _constraint_name(spec: Any) -> str:
    return re.split(r"[\s=<>!~]", str(spec).strip(), maxsplit=1)[0]


def _merge_mutex(base: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """``mutex_package``: own keys win; own ``run_constraints`` replace the base's
    constraint on the same package and add the others."""
    merged = {**base, **own}
    mine = list(own.get("run_constraints") or [])
    names = {_constraint_name(c) for c in mine}
    merged["run_constraints"] = [
        c for c in base.get("run_constraints") or [] if _constraint_name(c) not in names
    ] + mine
    return merged


def _merge_configs(base: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """A configuration on top of the one it extends: package lists are combined,
    ``mutex_package`` is merged, any other key of ``own`` replaces the base's."""
    merged = dict(base)
    for key, value in own.items():
        if key in _LAYERED_LISTS:
            merged[key] = list(dict.fromkeys(_names(base.get(key)) + _names(value)))
        elif key == "mutex_package" and isinstance(base.get(key), dict):
            merged[key] = _merge_mutex(base[key], value or {})
        else:
            merged[key] = value
    return merged


def _merge_per_package(base: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """Per-package settings: own keys of a package's entry win over the base's."""
    merged = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for package, entry in own.items():
        if isinstance(entry, dict) and isinstance(merged.get(package), dict):
            merged[package] = {**merged[package], **entry}
        else:
            merged[package] = entry
    return merged


def _load_layers(
    filepath: Path, target_platform: str, seen: tuple[Path, ...] = ()
) -> list[tuple[Path, dict[str, Any]]]:
    """The configuration and the ones it ``extends`` (resolved relative to the
    file), base first, each as (directory, selector-resolved content)."""
    filepath = filepath.resolve()
    if filepath in seen:
        chain = " -> ".join(str(p) for p in (*seen, filepath))
        raise ValueError(f"vinca.yaml extends itself: {chain}")
    conf = _load_yaml(filepath, target_platform) or {}
    for key in _PATH_KEYS:
        if conf.get(key):
            conf[key] = str((filepath.parent / conf[key]).resolve())
    base = conf.pop("extends", None)
    layers = (
        _load_layers(filepath.parent / base, target_platform, (*seen, filepath))
        if base
        else []
    )
    return [*layers, (filepath.parent, conf)]


def read_vinca_yaml(filepath: str | Path, target_platform: str | None = None) -> dict[str, Any]:
    """The configuration for the platform (default: this machine's), with

    - ``packages_select_by_deps`` without the packages in ``packages_exclude`` (not built,
      and dropped from other packages' dependencies) and ``packages_skip`` (not built);
    - ``_pkg_additional_info``: the pkg_additional_info.yaml next to each layer's file.
    """
    target_platform = get_conda_subdir(target_platform)
    conf: dict[str, Any] = {}
    additional_info: dict[str, Any] = {}
    for directory, layer in _load_layers(Path(filepath), target_platform):
        conf = _merge_configs(conf, layer)
        path = directory / "pkg_additional_info.yaml"
        if path.exists():
            additional_info = _merge_per_package(additional_info, _load_yaml(path, target_platform) or {})
    for key in ("packages_exclude", "packages_skip"):
        conf[key] = list(dict.fromkeys(_names(conf.get(key))))
    dropped = {name.replace("-", "_") for name in conf["packages_exclude"] + conf["packages_skip"]}
    conf["packages_select_by_deps"] = [
        name for name in _names(conf.get("packages_select_by_deps")) if name.replace("-", "_") not in dropped
    ]
    conf["_pkg_additional_info"] = additional_info
    return conf
