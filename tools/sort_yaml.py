"""Sort the repository's YAML files, keeping comments.

    pixi run sort [--check] [FILE...]    # default: every file of shared/ and distros/

- vinca.yaml: the items of the package lists, alphabetically; the conditional blocks
  (`- if: ... then: [...]`) stay at the end, each with its items sorted. Two blocks for
  the same condition in one list are an error (DuplicateConditionError): a later addition
  can land in the wrong one, and merging them needs someone to move the comments along.
- every other file: its top-level keys, entries with a build_number last.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
from io import StringIO
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

ROOT = Path(__file__).resolve().parent.parent

# Top-level keys whose list items should be sorted
LISTS_TO_SORT = {
    "packages_select_by_deps",
    "packages_exclude",
    "packages_skip",
}

# Regex for a simple list item line: "  - value" with optional inline comment
RE_SIMPLE_ITEM = re.compile(r"^  - (\S.*)$")
# Regex for the start of a conditional block: "  - if: ..."
RE_IF_BLOCK = re.compile(r"^  - if:")
# Regex capturing the condition text of a "  - if: <condition>" line
RE_IF_CONDITION = re.compile(r"^  - if:\s*(.+?)\s*$")
# Regex for a then-list item inside a conditional block: "      - value"
RE_THEN_ITEM = re.compile(r"^      - (\S.*)$")
# Regex for a top-level key
RE_TOP_KEY = re.compile(r"^(\S+):")


class DuplicateConditionError(ValueError):
    """Raised when the same `- if:` condition appears in more than one block
    under the same top-level list key."""


def _item_sort_key(line: str) -> str:
    """Extract sortable value from a list item line (lowercase, ignore comments)."""
    m = RE_SIMPLE_ITEM.match(line) or RE_THEN_ITEM.match(line)
    if m:
        val = m.group(1).split("#")[0].strip()
        return val.casefold()
    return line.casefold()


def sort_vinca_lists(path: Path) -> bool:
    """Sort list items in vinca.yaml in place. Returns True if changed."""
    text = path.read_text()
    lines = text.splitlines(keepends=True)

    result = []
    i = 0
    changed = False

    while i < len(lines):
        line = lines[i]

        # Check if this line starts a target list key
        m = RE_TOP_KEY.match(line)
        if m and m.group(1) in LISTS_TO_SORT:
            list_key = m.group(1)
            result.append(line)
            i += 1

            # Collect all content belonging to this list
            simple_items = []  # plain "  - value" lines
            if_blocks = []  # multi-line conditional blocks
            current_if_block = None

            while i < len(lines):
                line = lines[i]

                # Next top-level key or end of list
                if RE_TOP_KEY.match(line):
                    break

                # Blank line
                if line.strip() == "":
                    if current_if_block is not None:
                        current_if_block.append(line)
                    # Skip blank lines between simple items (sorting removes grouping)
                    i += 1
                    continue

                # Comment-only line at list level (e.g. "  # These packages...")
                if line.startswith("  #") and not line.startswith("      "):
                    # Only finalize if current block has actual if/then content
                    if current_if_block is not None and any(
                        RE_IF_BLOCK.match(bl) for bl in current_if_block
                    ):
                        if_blocks.append(current_if_block)
                        current_if_block = [line]
                    elif current_if_block is not None:
                        current_if_block.append(line)
                    else:
                        current_if_block = [line]
                    i += 1
                    continue

                # Start of conditional block: "  - if: ..."
                if RE_IF_BLOCK.match(line):
                    # If a previous if-block is already open (no blank line or
                    # comment separated it from this one), close it first.
                    # Otherwise this new block's "then:" would be treated as a
                    # continuation of the previous one's, and sorting would
                    # pool both blocks' items together and redistribute them
                    # across the block boundary.
                    if current_if_block is not None and any(
                        RE_IF_BLOCK.match(bl) for bl in current_if_block
                    ):
                        if_blocks.append(current_if_block)
                        current_if_block = [line]
                    else:
                        if current_if_block is None:
                            current_if_block = []
                        current_if_block.append(line)
                    i += 1
                    continue

                # Inside conditional block (then:, items, etc.)
                if current_if_block is not None:
                    current_if_block.append(line)
                    i += 1
                    continue

                # Simple list item: "  - value"
                if RE_SIMPLE_ITEM.match(line):
                    simple_items.append(line)
                    i += 1
                    continue

                # Something unexpected; pass through
                result.append(line)
                i += 1
                continue

            # Finalize any pending if-block
            if current_if_block is not None:
                if_blocks.append(current_if_block)

            # Reject duplicate conditions: two separate "- if:" blocks for the
            # same condition under the same list key. See module docstring.
            seen_conditions = {}
            for block in if_blocks:
                cond_match = RE_IF_CONDITION.match(block[0])
                if not cond_match:
                    continue
                condition = cond_match.group(1)
                if condition in seen_conditions:
                    raise DuplicateConditionError(
                        f"{list_key}: condition {condition!r} appears in more "
                        f"than one '- if:' block. Merge them into a single "
                        f"block (each item may need its own comment moved "
                        f"inline first, since sorting the merged then: list "
                        f"can otherwise separate a standalone comment from "
                        f"the item it was meant to describe)."
                    )
                seen_conditions[condition] = True

            # Sort simple items
            sorted_simple = sorted(simple_items, key=_item_sort_key)
            if sorted_simple != simple_items:
                changed = True

            # Sort then-lists inside each if-block
            for block in if_blocks:
                then_items = []
                then_indices = []
                blank_indices = []
                in_then = False
                for bi, bline in enumerate(block):
                    if bline.strip() == "then:":
                        in_then = True
                        continue
                    if in_then:
                        if RE_THEN_ITEM.match(bline):
                            then_items.append(bline)
                            then_indices.append(bi)
                        elif bline.strip() == "":
                            blank_indices.append(bi)

                sorted_then = sorted(then_items, key=_item_sort_key)
                if sorted_then != then_items:
                    changed = True
                    for bi, bline in zip(then_indices, sorted_then):
                        block[bi] = bline

                # Remove blank lines between then-items (sorting removes grouping)
                for bi in reversed(blank_indices):
                    # Only remove if between then-items (not trailing)
                    if any(ti < bi for ti in then_indices) and any(
                        ti > bi for ti in then_indices
                    ):
                        block.pop(bi)
                        changed = True

            # Write: sorted simple items, then if-blocks
            for item in sorted_simple:
                result.append(item)

            for block in if_blocks:
                # Strip trailing blank lines from block
                while block and block[-1].strip() == "":
                    block.pop()
                # Ensure single blank line before block
                if result and result[-1].strip() != "":
                    result.append("\n")
                for bline in block:
                    result.append(bline)
            # Trailing blank line after all blocks
            if if_blocks:
                result.append("\n")

            # Ensure blank line after the list if next line is a key
            if result and result[-1].strip() != "":
                result.append("\n")

            continue

        # Non-target line, pass through
        result.append(line)
        i += 1

    new_text = "".join(result)
    if new_text != text:
        changed = True
        path.write_text(new_text)
    return changed


def _contains_build_number(value: object) -> bool:
    return isinstance(value, dict) and "build_number" in value


def _mapping_sort_key(key: object, data: CommentedMap) -> tuple[int, str]:
    # Keep regular entries first, and group build_number overrides at the bottom.
    has_build_number = _contains_build_number(data[key])
    return (1 if has_build_number else 0, str(key).casefold())


def sort_mapping_keys(path: Path) -> bool:
    """Sort top-level keys of a YAML mapping file in place. Returns True if changed."""
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096

    text_before = path.read_text()
    data = yaml.load(text_before)
    if not hasattr(data, "keys"):
        return False

    sorted_keys = sorted(data.keys(), key=lambda key: _mapping_sort_key(key, data))
    if list(data.keys()) == sorted_keys:
        return False

    new_data = CommentedMap()
    if data.ca and data.ca.comment:
        new_data.ca.comment = data.ca.comment
    for key in sorted_keys:
        new_data[key] = data[key]
        if key in data.ca.items:
            new_data.ca.items[key] = data.ca.items[key]

    buf = StringIO()
    yaml.dump(new_data, buf)
    text_after = buf.getvalue()
    if text_after != text_before:
        path.write_text(text_after)
        return True
    return False


def distro_files(directory: Path) -> list[Path]:
    """The files to sort in distros/<distro>."""
    names = ("vinca.yaml", "pkg_additional_info.yaml", "rosdistro_additional_recipes.yaml")
    return [directory / name for name in names if (directory / name).is_file()]


def all_files() -> list[Path]:
    files = [ROOT / "shared" / name for name in ("vinca.yaml", "robostack.yaml", "pkg_additional_info.yaml")]
    for vinca in sorted((ROOT / "distros").glob("*/vinca.yaml")):
        files += distro_files(vinca.parent)
    return files


def sort_file(path: Path, check: bool = False) -> bool:
    """Sort the file (with check: only a copy of it). Returns whether it changed."""
    sort = sort_vinca_lists if path.name == "vinca.yaml" else sort_mapping_keys
    if not check:
        return sort(path)
    with tempfile.TemporaryDirectory() as tmp:
        return sort(Path(shutil.copy2(path, tmp)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", type=Path, help="default: every file of shared/ and distros/")
    parser.add_argument("--check", action="store_true", help="only check, exit 1 if a file isn't sorted")
    args = parser.parse_args(argv)
    failed = False
    for path in args.files or all_files():
        try:
            changed = sort_file(path, args.check)
        except (DuplicateConditionError, OSError) as error:
            print(f"ERROR: {path}: {error}", file=sys.stderr)
            failed = True
            continue
        print(f"{('UNSORTED' if args.check else 'SORTED') if changed else 'OK'}: {path}")
        failed |= args.check and changed
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
