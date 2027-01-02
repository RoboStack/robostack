"""Render and update the conda-forge pinning (`pixi run rs <distro> render-pinning`).

``vinca_pinning.yaml`` (assembled in distros/<distro>/work by robostack.py) contains only
the provenance of the global pinning file: an exact conda-forge-pinning package version,
migrations applied on top of it, and local overrides. This module turns it into the
``conda_build_config.yaml`` used by rattler-build.
"""

from __future__ import annotations

import asyncio
import functools
import io
import json
import re
import tarfile
import time
import zipfile
from compression import zstd
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterator, Literal, Mapping, Optional, Sequence, Union, cast
from urllib.parse import quote

import rattler
import requests
import ruamel.yaml
from ruamel.yaml.tokens import CommentToken

from variant_algebra import variant_add
from robostack import PLATFORMS
from vinca_config import selector_matches

PINNING_PACKAGE = "conda-forge-pinning"
MIGRATION_STATUS_URL = (
    "https://raw.githubusercontent.com/regro/cf-graph-countyfair/master/"
    "status/migration_json/{migration}.json"
)
FEEDSTOCK_OUTPUT_URL = (
    "https://raw.githubusercontent.com/conda-forge/feedstock-outputs/main/"
    "outputs/{shards}/{package}.json"
)
STATUS_CATEGORIES = (
    "done",
    "in-pr",
    "awaiting-pr",
    "awaiting-parents",
    "not-solvable",
    "bot-error",
)


class PinningError(RuntimeError):
    """A pinning file could not be downloaded, interpreted, or updated."""


def _yaml() -> Any:
    yaml = ruamel.yaml.YAML()
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def _request(url: str, *, timeout: int = 60, attempts: int = 4) -> Any:
    """GET with retries: anaconda.org times out or answers 5xx now and then."""
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(url, timeout=timeout)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            missing = status is not None and 400 <= status < 500 and status != 429
            if missing or attempt == attempts:
                raise PinningError(f"Could not download {url}: {exc}") from exc
            time.sleep(5 * attempt)


def _pinning_records() -> list[Any]:
    """Every conda-forge-pinning build on conda-forge. py-rattler fetches (and caches) the
    index of just this package; anaconda.org's API takes many seconds for the same."""
    try:
        [records] = asyncio.run(
            rattler.Gateway().query(
                [rattler.Channel("conda-forge")], ["noarch"], [PINNING_PACKAGE], recursive=False
            )
        )
    except Exception as exc:  # noqa: BLE001 - network errors come as several types
        raise PinningError(f"Could not read conda-forge's index of {PINNING_PACKAGE}: {exc}") from exc
    return list(records)


def _newest(records: list[Any]) -> tuple[str, str]:
    """(version, artifact URL) of the record built last."""
    record = max(records, key=lambda record: (record.timestamp, record.build_number))
    return str(record.version), record.url


def get_latest_pinning_distribution() -> tuple[str, str]:
    """Return the newest conda-forge-pinning version and artifact URL."""
    records = _pinning_records()
    if not records:
        raise PinningError(f"No {PINNING_PACKAGE} package found on conda-forge")
    return _newest(records)


def get_pinning_distribution(version: str) -> str:
    """Return the artifact URL for an exact conda-forge-pinning version."""
    records = [record for record in _pinning_records() if str(record.version) == version]
    if not records:
        raise PinningError(f"No artifact found for {PINNING_PACKAGE} {version}")
    return _newest(records)[1]


def _read_tar_members(
    fileobj: Any, *, mode: Literal["r|", "r:bz2"]
) -> dict[str, bytes]:
    """Extract only the base config and migration YAML files from a package tarball."""
    files = {}
    with tarfile.open(fileobj=fileobj, mode=mode) as archive:
        for member in archive:
            if not member.isfile():
                continue
            name = member.name.lstrip("./")
            if name == "conda_build_config.yaml" or (
                name.startswith("share/conda-forge/migrations/")
                and name.endswith(".yaml")
            ):
                extracted = archive.extractfile(member)
                if extracted is not None:
                    files[name] = extracted.read()
    return files


def _read_pinning_package(payload: bytes) -> tuple[bytes, dict[str, bytes]]:
    """Parse supported pinning artifacts into base-config bytes and named migrations.

    Raises ``PinningError`` when the artifact lacks the required package members.
    """
    stream = io.BytesIO(payload)
    if zipfile.is_zipfile(stream):
        with zipfile.ZipFile(stream) as archive:
            package_members = [
                name
                for name in archive.namelist()
                if name.startswith("pkg-") and name.endswith(".tar.zst")
            ]
            if len(package_members) != 1:
                raise PinningError("Invalid .conda artifact: package archive not found")
            compressed = archive.read(package_members[0])
        with zstd.open(io.BytesIO(compressed)) as reader:
            files = _read_tar_members(reader, mode="r|")
    else:
        try:
            files = _read_tar_members(io.BytesIO(payload), mode="r:bz2")
        except tarfile.TarError as exc:
            raise PinningError("Unsupported conda-forge-pinning artifact") from exc

    base = files.pop("conda_build_config.yaml", None)
    if base is None:
        raise PinningError("conda_build_config.yaml is missing from pinning artifact")
    migrations = {
        Path(name).stem: content
        for name, content in files.items()
        if Path(name).suffix == ".yaml"
    }
    return base, migrations


@functools.cache  # the distributions share one version
def download_pinning_package(
    version: str, *, artifact_url: Optional[str] = None
) -> tuple[bytes, dict[str, bytes]]:
    """Download and parse a versioned pinning artifact, or the supplied artifact URL."""
    url = artifact_url or get_pinning_distribution(version)
    return _read_pinning_package(_request(url).content)


def _pinning_spec_fields(
    data: Mapping[str, Any],
) -> tuple[str, list[str], Mapping[str, Any]]:
    """Validate and normalize version, migration, and override fields from a pinning spec."""
    version = data.get("conda_forge_pinning_version")
    migrations = data.get("migrations", [])
    overrides = data.get("pinning_overrides")
    if overrides is None:
        overrides = data.get("overrides", {})
    if version is None:
        raise PinningError("Missing 'conda_forge_pinning_version'")
    if not isinstance(migrations, list) or not all(
        isinstance(item, str) for item in migrations
    ):
        raise PinningError("'migrations' must be a list of migration names")
    if not isinstance(overrides, dict):
        raise PinningError("'pinning_overrides' must be a mapping")
    return str(version), migrations, overrides


def _migration_name(name: str) -> str:
    """Return a safe migration stem, rejecting path-like or malformed names."""
    name = name.removesuffix(".yaml")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise PinningError(f"Invalid migration name: {name!r}")
    return name


def _take_comment(target: Any, source: Any, key: str) -> None:
    """Replace the comment below the key with source's, if it has one, and keep a
    selector beside the key (`key:  # [unix]`)."""
    own = source.ca.items.get(key)
    if not own or not own[3]:
        return
    beside = (target.ca.items.get(key) or [None] * 4)[2]
    if beside is None:
        target.ca.items[key] = own
        return
    # ruamel.yaml keeps the rest of the key's line and the comment below it in one token
    text = beside.value.split("\n", 1)[0] + "\n"
    for token in own[3]:
        text += " " * token.start_mark.column + token.value
    target.ca.items[key] = [None, None, CommentToken(text, beside.start_mark, None), None]


def _overlay(target: Any, source: Any) -> None:
    removed_keys = {key for key, value in source.items() if value is None}
    for key, value in source.items():
        if key == "migrator_ts" or str(key).startswith("__"):
            continue
        if value is None:
            target.pop(key, None)
        else:
            target[key] = value
            _take_comment(target, source, key)
    if removed_keys and "zip_keys" in target:
        groups = [
            group for group in target["zip_keys"] if not set(group) <= removed_keys
        ]
        if groups:
            target["zip_keys"] = groups
        else:
            target.pop("zip_keys")


def _migration_timestamp(payload: bytes) -> float:
    data = _yaml().load(payload.decode("utf-8")) or {}
    return float(data.get("migrator_ts", -1.0))


def _validate_zipped_overrides(rendered: Any, overrides: Any) -> None:
    """Reject partial overrides of zip-key groups that would break value alignment."""
    override_keys = set(overrides)
    for group in rendered.get("zip_keys", []):
        group = set(group)
        touched = group & override_keys
        missing = group - override_keys
        if touched and missing:
            raise PinningError(
                "Pinning overrides must update an entire zip_keys group; "
                f"{', '.join(sorted(touched))} also requires "
                f"{', '.join(sorted(missing))}"
            )
        removed = {key for key in group if key in overrides and overrides[key] is None}
        if removed and removed != group:
            raise PinningError(
                "Pinning overrides must remove every member of a zip_keys group; "
                f"{', '.join(sorted(removed))} also requires "
                f"{', '.join(sorted(group - removed))}: null"
            )


def _format_rendered_yaml(payload: str) -> str:
    """Normalize emitted YAML while preserving selectors on empty list items."""

    lines = payload.splitlines()
    formatted = []
    index = 0
    while index < len(lines):
        line = lines[index].rstrip(" \t")
        if re.fullmatch(r"\s*-", line) and index + 1 < len(lines):
            following = lines[index + 1].rstrip(" \t")
            comment = re.fullmatch(r"(\s+)(#.*)", following)
            if comment and len(comment.group(1)) > len(line):
                formatted.append(
                    line + " " * (len(comment.group(1)) - len(line)) + comment.group(2)
                )
                index += 2
                continue
        formatted.append(line)
        index += 1
    return "\n".join(formatted) + "\n"


def render_pinning(
    config_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    package: Optional[tuple[bytes, Mapping[str, bytes]]] = None,
) -> Any:
    """Render a pinning spec by applying ordered migrations and local overrides.

    Raises ``PinningError`` for invalid inputs, unavailable selected migrations, or failed merges.
    """
    yaml = _yaml()
    config_path = Path(config_path)
    output_path = Path(output_path)
    try:
        with config_path.open(encoding="utf-8") as stream:
            spec = yaml.load(stream) or {}
    except OSError as exc:
        raise PinningError(f"Could not read {config_path}: {exc}") from exc
    version, selected_migrations, overrides = _pinning_spec_fields(spec)
    if package is None:
        base_payload, migration_payloads = download_pinning_package(version)
    else:
        base_payload, migration_payloads = package

    rendered: Any = yaml.load(base_payload.decode("utf-8")) or {}
    migration_names = {_migration_name(name): name for name in selected_migrations}
    missing = sorted(set(migration_names) - set(migration_payloads))
    if missing:
        raise PinningError(
            "Migrations not present in conda-forge-pinning "
            f"{version}: {', '.join(missing)}"
        )
    ordered_migrations = sorted(
        migration_names,
        key=lambda name: (_migration_timestamp(migration_payloads[name]), name),
    )
    for migration in ordered_migrations:
        migration_config = yaml.load(migration_payloads[migration].decode("utf-8"))
        try:
            rendered = cast(Any, variant_add(rendered, migration_config or {}))
        except (KeyError, RuntimeError, TypeError, ValueError) as exc:
            raise PinningError(f"Could not apply migration {migration}: {exc}") from exc
    _validate_zipped_overrides(rendered, overrides)
    _overlay(rendered, overrides)
    rendered.yaml_set_start_comment(
        "Generated by `pixi run render-pinning` from shared/pinning and distro.yaml.\n"
        "Do not edit this file directly."
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    stream = io.StringIO()
    yaml.dump(rendered, stream)
    output_path.write_text(_format_rendered_yaml(stream.getvalue()), encoding="utf-8")
    return rendered


def dependency_name(requirement: Any) -> Optional[str]:
    if not isinstance(requirement, str) or requirement.startswith("${{"):
        return None
    name = requirement.split()[0]
    if name.startswith(("ros-", "ros2-")):
        return None
    return name


def walk_requirements(value: Any) -> Iterator[str]:
    """Yield requirement strings recursively, following both conditional branches."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from walk_requirements(item)
    elif isinstance(value, dict):
        if "if" in value and "then" in value:
            branches = (value.get("then"), value.get("else"))
        else:
            branches = value.values()
        for item in branches:
            yield from walk_requirements(item)


def _normalized(name: str) -> str:
    return name.lower().replace("_", "-")


def _feedstock_output_url(package: str) -> str:
    prefix = (package.lower() + "zzz")[:3]
    shards = "/".join(prefix)
    return FEEDSTOCK_OUTPUT_URL.format(
        shards=shards, package=quote(package.lower(), safe="")
    )


def package_feedstocks(package: str) -> set[str]:
    """Look up package-producing feedstocks, falling back to the package name on lookup failure."""
    url = _feedstock_output_url(package)
    try:
        response = requests.get(url, timeout=30)
        if response.status_code == 404:
            return {package}
        response.raise_for_status()
        feedstocks = response.json().get("feedstocks", [])
    except (requests.RequestException, ValueError):
        return {package}
    return set(feedstocks) or {package}


def get_migration_status(migration: str) -> Optional[dict[str, Any]]:
    """Fetch migration status, returning ``None`` only when no status record exists."""
    url = MIGRATION_STATUS_URL.format(migration=quote(migration.lower(), safe=""))
    try:
        response = requests.get(url, timeout=60)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise PinningError(
            f"Could not read conda-forge status for migration {migration}: {exc}"
        ) from exc


def migration_pin_keys(payload: bytes) -> set[str]:
    data = _yaml().load(payload.decode("utf-8")) or {}
    return {
        _normalized(str(key))
        for key in data
        if key != "migrator_ts" and not str(key).startswith("__")
    }


def _is_paused_migration(payload: bytes) -> bool:
    data = _yaml().load(payload.decode("utf-8")) or {}
    return bool((data.get("__migrator") or {}).get("paused", False))


def _comment_selector(comment: Any) -> Optional[str]:
    if comment is None:
        return None
    match = re.search(r"#\s*\[(.+)]", comment.value)
    return match.group(1) if match else None


def _migration_selectors(data: Any) -> Iterator[Optional[str]]:
    """Yield selector expressions for each top-level variant value."""
    for key, value in data.items():
        if key == "migrator_ts" or str(key).startswith("__"):
            continue
        key_comment = data.ca.items.get(key, [None, None, None])[2]
        key_selector = _comment_selector(key_comment)
        if isinstance(value, list):
            value_with_comments: Any = value
            for index in range(len(value)):
                item_comment = value_with_comments.ca.items.get(index, [None])[0]
                item_selector = _comment_selector(item_comment)
                if key_selector and item_selector:
                    yield f"({key_selector}) and ({item_selector})"
                else:
                    yield key_selector or item_selector
        else:
            yield key_selector


def _migration_applies_to_platforms(payload: bytes, platforms: Sequence[str]) -> bool:
    """Return whether migration allowlists or selectors affect any requested platform."""
    data = _yaml().load(payload.decode("utf-8")) or {}
    migrator = data.get("__migrator") or {}
    allowlist = set(migrator.get("platform_allowlist", []))
    if allowlist and not allowlist.intersection(platforms):
        return False
    selectors = list(_migration_selectors(data))
    if not selectors or any(selector is None for selector in selectors):
        return True
    try:
        return any(
            selector_matches(selector, platform)
            for selector in selectors
            if selector is not None
            for platform in platforms
        )
    except ValueError:
        return True  # can't tell: rendering reports the selector if the migration is used


def _status_sets(status: Any) -> tuple[set[str], set[str]]:
    values = {
        category: {_normalized(name) for name in status.get(category, [])}
        for category in STATUS_CATEGORIES
    }
    participants = set().union(*values.values())
    return values["done"], participants


def select_completed_migrations(
    migration_payloads: Mapping[str, bytes],
    dependencies: set[str],
    existing_migrations: Sequence[str] = (),
    platforms: Optional[Sequence[str]] = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Select applicable active migrations complete for relevant dependency feedstocks.

    Already-applied migrations remain selected, including paused or platform-inapplicable ones.
    """
    existing = {_migration_name(name) for name in existing_migrations}
    candidates = {
        name: payload
        for name, payload in migration_payloads.items()
        if not _is_paused_migration(payload) or name in existing
        if platforms is None
        or name in existing
        or _migration_applies_to_platforms(payload, platforms)
    }

    statuses = {}
    with ThreadPoolExecutor(max_workers=12) as executor:
        futures = {
            executor.submit(get_migration_status, name): name for name in candidates
        }
        for future in as_completed(futures):
            statuses[futures[future]] = future.result()

    all_participants = set()
    for status in statuses.values():
        if status is not None:
            _, participants = _status_sets(status)
            all_participants.update(participants)

    direct_feedstocks = {}
    unmatched = [
        dependency
        for dependency in dependencies
        if _normalized(dependency) not in all_participants
    ]
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {
            executor.submit(package_feedstocks, dependency): dependency
            for dependency in unmatched
        }
        for future in as_completed(futures):
            direct_feedstocks[futures[future]] = future.result()

    dependency_feedstocks = {_normalized(name) for name in dependencies}
    for feedstocks in direct_feedstocks.values():
        dependency_feedstocks.update(_normalized(name) for name in feedstocks)

    selected = []
    reports = []
    normalized_dependencies = {_normalized(name) for name in dependencies}
    for name in sorted(candidates):
        status = statuses.get(name)
        if name in existing:
            selected.append(name)
            reports.append((name, "kept (already applied)"))
            continue
        if status is None:
            reports.append((name, "skipped (status unavailable)"))
            continue
        done, participants = _status_sets(status)
        relevant = dependency_feedstocks & participants
        directly_pinned = normalized_dependencies & migration_pin_keys(
            candidates[name]
        )
        pending = relevant - done
        if not pending and (relevant or directly_pinned):
            selected.append(name)
            reports.append((name, f"selected ({len(relevant)} dependencies done)"))
        elif pending:
            sample = ", ".join(sorted(pending)[:5])
            reports.append((name, f"waiting for {sample}"))
        else:
            reports.append((name, "not relevant to generated recipes"))
    return selected, reports


def update_pinning(
    config_path: Union[str, Path],
    dependencies: set[str],
    *,
    platforms: Sequence[str] = PLATFORMS,
    latest_distribution: Optional[tuple[str, str]] = None,
) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Update a pinning spec to the latest base package and the migrations that are done
    for the dependencies (the names of the conda packages the distributions use)."""
    config_path = Path(config_path)
    yaml = _yaml()
    if config_path.exists():
        with config_path.open(encoding="utf-8") as stream:
            spec = yaml.load(stream) or {}
        _, existing_migrations, _ = _pinning_spec_fields(spec)
    else:
        spec = ruamel.yaml.comments.CommentedMap()
        spec["conda_forge_pinning_version"] = ""
        spec["migrations"] = ruamel.yaml.comments.CommentedSeq()
        spec["pinning_overrides"] = ruamel.yaml.comments.CommentedMap()
        existing_migrations = []

    version, artifact_url = latest_distribution or get_latest_pinning_distribution()
    _, migration_payloads = download_pinning_package(version, artifact_url=artifact_url)
    migrations, reports = select_completed_migrations(
        migration_payloads,
        set(dependencies),
        existing_migrations,
        platforms=platforms,
    )

    # Canonicalize legacy field names while leaving the override mapping untouched.
    spec["conda_forge_pinning_version"] = version
    spec["migrations"] = migrations
    if "overrides" in spec and "pinning_overrides" not in spec:
        spec["pinning_overrides"] = spec.pop("overrides")
    spec.setdefault("pinning_overrides", ruamel.yaml.comments.CommentedMap())
    with config_path.open("w", encoding="utf-8") as stream:
        yaml.dump(spec, stream)
    return version, migrations, reports
