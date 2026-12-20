#!/usr/bin/env python3
"""Embed the plugin manifest v2 into a WASM binary custom section.

The Phira-mp+ host resolves plugin capability declarations in this order:
embedded ``pmp-manifest`` custom section -> sibling ``<stem>.manifest.json`` ->
legacy ``<stem>.capabilities.json`` -> default grant.  This script implements the
first step for release artifacts: it appends the manifest JSON as a top-level
custom section named ``pmp-manifest`` to a WASM binary.

Bytes appended to the end of the binary::

    0x00                         custom section id
    LEB128(payload length)       payload = name length field + name + JSON
    LEB128(name length)
    "pmp-manifest"
    <manifest JSON bytes, UTF-8>

The operation is idempotent: when the same manifest is already embedded the file
is left untouched.  If a different (or duplicate) ``pmp-manifest`` section is
present, all of them are removed and one clean section is appended at the end.
Non-``pmp-manifest`` sections are preserved byte-for-byte.

Usage::

    embed_manifest.py WASM MANIFEST [--cargo-toml PATH] [--expect-version VERSION]
    embed_manifest.py --check WASM [MANIFEST] [--cargo-toml PATH] [--expect-version VERSION]
    embed_manifest.py --validate MANIFEST [--cargo-toml PATH] [--expect-version VERSION]

``--cargo-toml`` cross-checks the manifest ``name``/``version`` against a
``Cargo.toml`` ``[package]`` table (used by CI to keep the manifest and the
plugin crate version in sync).  ``--expect-version`` additionally requires the
manifest ``version`` to equal a given release version.

Note: the optional ``entry`` field is schema-validated only.  The host does not
match an embedded manifest's ``entry`` against the wasm file name; a sibling
``<stem>.manifest.json`` fallback is matched by the host when it is loaded.

Only the Python 3 standard library is required.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

MANIFEST_SECTION_NAME = "pmp-manifest"
WASM_MAGIC = b"\x00asm"

# Core modules and component-model binaries share the same top-level section
# framing (section id byte, u32 LEB128 payload length, payload).
WASM_VERSIONS = {
    b"\x01\x00\x00\x00": "core module",
    b"\x0d\x00\x01\x00": "component",
    b"\x0a\x00\x01\x00": "legacy component",
}

# Fields accepted by the product manifest v2 parser (unknown fields are
# rejected by the host, so the tooling rejects them too).
ALLOWED_MANIFEST_KEYS = frozenset(
    {
        "schema_version",
        "name",
        "version",
        "api_version",
        "author",
        "description",
        "entry",
        "capabilities",
        "update",
    }
)

# Unlike the host parser (where most fields are optional), this script requires
# the identity fields and an explicit capability list so an embedded manifest
# can never silently omit the plugin's capability grant.
REQUIRED_MANIFEST_KEYS = frozenset(
    {"schema_version", "name", "version", "api_version", "capabilities"}
)

# Capability catalog exposed by the host (`capabilities/mod.rs`).  Declaring a
# capability outside this set makes the host refuse to load the plugin.
ALLOWED_CAPABILITIES = frozenset(
    {
        "state.read",
        "send",
        "ext",
        "config",
        "file.read",
        "file.write",
        "plugin.call",
        "plugin.register",
        "http",
        "room.manage",
        "admin",
        "crypto",
        "timer",
        "tcp",
        "room-state",
        "handler",
    }
)

MAX_NAME_LEN = 128
MAX_VERSION_LEN = 64
MAX_CAPABILITY_LEN = 64


class EmbedError(Exception):
    """A user-facing validation or WASM format error."""


@dataclass(frozen=True)
class Section:
    """One top-level WASM section, located by absolute file offsets."""

    section_id: int
    start: int
    end: int
    payload_start: int
    name: Optional[str] = None
    content_start: Optional[int] = None


# ---------------------------------------------------------------------------
# Manifest parsing / validation
# ---------------------------------------------------------------------------


def _pairs_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise EmbedError(f"duplicate JSON key '{key}'")
        obj[key] = value
    return obj


def _reject_json_constant(value: str) -> Any:
    raise EmbedError(f"non-standard JSON constant '{value}' is not allowed")


def _is_identifier_byte(byte: int) -> bool:
    """Whether ``byte`` is an ASCII letter/digit or one of ``_``, ``-``, ``.``."""
    return (
        0x30 <= byte <= 0x39
        or 0x41 <= byte <= 0x5A
        or 0x61 <= byte <= 0x7A
        or byte in b"_-."
    )


def _validate_name(name: Any) -> None:
    if not isinstance(name, str):
        raise EmbedError("invalid manifest field 'name': must be a string")
    if not name:
        raise EmbedError("invalid manifest field 'name': must not be empty")
    if len(name.encode("utf-8")) > MAX_NAME_LEN:
        raise EmbedError(f"invalid manifest field 'name': must be at most {MAX_NAME_LEN} bytes")
    if name in (".", ".."):
        raise EmbedError("invalid manifest field 'name': must not be a path component")
    if not all(_is_identifier_byte(byte) for byte in name.encode("utf-8")):
        raise EmbedError(
            "invalid manifest field 'name': only ASCII letters, digits, '_', '-' and '.' are allowed"
        )


def _is_numeric(value: str) -> bool:
    return bool(value) and value.isascii() and value.isdigit()


def _validate_version(version: Any) -> None:
    if not isinstance(version, str):
        raise EmbedError("invalid manifest field 'version': must be a string")
    if not version:
        raise EmbedError("invalid manifest field 'version': must not be empty")
    if len(version.encode("utf-8")) > MAX_VERSION_LEN:
        raise EmbedError(
            f"invalid manifest field 'version': must be at most {MAX_VERSION_LEN} bytes"
        )
    core = version.split("-", 1)[0].split("+", 1)[0]
    parts = core.split(".")
    if len(parts) != 3 or not all(_is_numeric(part) for part in parts):
        raise EmbedError(
            "invalid manifest field 'version': must be major.minor.patch with numeric components"
        )
    suffix_at = min(
        (index for index in (version.find("-"), version.find("+")) if index != -1),
        default=-1,
    )
    if suffix_at != -1 and suffix_at + 1 == len(version):
        raise EmbedError(
            "invalid manifest field 'version': suffix after '-' or '+' must not be empty"
        )


def _validate_entry(entry: Any) -> None:
    if entry is None:
        return
    if not isinstance(entry, str):
        raise EmbedError("invalid manifest field 'entry': must be a string")
    if not entry:
        raise EmbedError("invalid manifest field 'entry': must not be empty")
    if "/" in entry or "\\" in entry:
        raise EmbedError(
            "invalid manifest field 'entry': must be a file name inside the plugin directory, not a path"
        )
    if entry in (".", ".."):
        raise EmbedError("invalid manifest field 'entry': must not be a path component")
    if not entry.endswith(".wasm"):
        raise EmbedError("invalid manifest field 'entry': must end with '.wasm'")


def _validate_repository(repository: Any) -> None:
    if not isinstance(repository, str):
        raise EmbedError("invalid manifest field 'update.repository': must be a string")
    parts = repository.split("/")
    if len(parts) != 2:
        raise EmbedError("invalid manifest field 'update.repository': must be in 'owner/repo' form")

    def segment_ok(segment: str) -> bool:
        if not segment or segment in (".", ".."):
            return False
        return all(_is_identifier_byte(byte) for byte in segment.encode("utf-8"))

    if not all(segment_ok(part) for part in parts):
        raise EmbedError(
            "invalid manifest field 'update.repository': owner and repo must use ASCII letters, digits, '_', '-' and '.'"
        )


def _validate_capabilities(capabilities: Any) -> None:
    if not isinstance(capabilities, list):
        raise EmbedError("invalid manifest field 'capabilities': must be an array of strings")
    seen: set[str] = set()
    for capability in capabilities:
        if not isinstance(capability, str):
            raise EmbedError(
                "invalid manifest field 'capabilities': entries must be strings"
            )
        if not capability:
            raise EmbedError(
                "invalid manifest field 'capabilities': entries must not be empty"
            )
        encoded = capability.encode("utf-8")
        if len(encoded) > MAX_CAPABILITY_LEN:
            raise EmbedError(
                f"invalid manifest field 'capabilities': capability names must be at most {MAX_CAPABILITY_LEN} bytes"
            )
        if not all(_is_identifier_byte(byte) for byte in encoded):
            raise EmbedError(
                f"invalid manifest field 'capabilities': invalid capability name '{capability}'"
            )
        if capability in seen:
            raise EmbedError(
                f"invalid manifest field 'capabilities': duplicate capability '{capability}'"
            )
        seen.add(capability)
        if capability not in ALLOWED_CAPABILITIES:
            raise EmbedError(
                f"invalid manifest field 'capabilities': unknown capability '{capability}'"
            )


def validate_manifest_object(obj: Any, label: str = "manifest") -> dict[str, Any]:
    """Validate a parsed manifest v2 object and return it."""
    if not isinstance(obj, dict):
        raise EmbedError(f"{label} must be a JSON object")

    unknown = sorted(set(obj) - ALLOWED_MANIFEST_KEYS)
    if unknown:
        raise EmbedError(f"{label} has unknown field(s): {', '.join(unknown)}")

    missing = sorted(REQUIRED_MANIFEST_KEYS - set(obj))
    if missing:
        raise EmbedError(f"{label} is missing required field(s): {', '.join(missing)}")

    if type(obj["schema_version"]) is not int or obj["schema_version"] != 2:
        raise EmbedError(
            f"invalid manifest field 'schema_version': got {obj['schema_version']!r}, expected 2"
        )
    if type(obj["api_version"]) is not int or obj["api_version"] != 3:
        raise EmbedError(
            f"invalid manifest field 'api_version': got {obj['api_version']!r}, expected 3"
        )

    _validate_name(obj["name"])
    _validate_version(obj["version"])
    _validate_entry(obj.get("entry"))
    _validate_capabilities(obj["capabilities"])

    for field in ("author", "description"):
        if field in obj and not isinstance(obj[field], str):
            raise EmbedError(f"invalid manifest field '{field}': must be a string")

    if "update" in obj and obj["update"] is not None:
        update = obj["update"]
        if not isinstance(update, dict):
            raise EmbedError("invalid manifest field 'update': must be an object")
        update_unknown = sorted(set(update) - {"repository"})
        if update_unknown:
            raise EmbedError(
                f"invalid manifest field 'update': unknown field(s): {', '.join(update_unknown)}"
            )
        if "repository" not in update:
            raise EmbedError(
                "invalid manifest field 'update': missing required field 'repository'"
            )
        _validate_repository(update["repository"])

    return obj


def _reject_unpaired_surrogates(value: Any, path: str) -> None:
    """Reject lone UTF-16 surrogates, which the host's JSON parser refuses."""
    if isinstance(value, str):
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise EmbedError(f"{path} contains an unpaired surrogate code point")
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_unpaired_surrogates(key, f"{path} key")
            _reject_unpaired_surrogates(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_unpaired_surrogates(item, f"{path}[{index}]")


def parse_manifest_bytes(raw: bytes, label: str = "manifest") -> dict[str, Any]:
    """Parse UTF-8 JSON manifest bytes, rejecting duplicate keys and bad fields."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EmbedError(f"{label} is not valid UTF-8: {exc}") from None
    try:
        obj = json.loads(
            text,
            object_pairs_hook=_pairs_without_duplicates,
            parse_constant=_reject_json_constant,
        )
    except EmbedError as exc:
        raise EmbedError(f"{label} is not valid JSON: {exc}") from None
    except json.JSONDecodeError as exc:
        raise EmbedError(f"{label} is not valid JSON: {exc}") from None
    _reject_unpaired_surrogates(obj, label)
    return validate_manifest_object(obj, label=label)


# ---------------------------------------------------------------------------
# Cargo.toml cross-check
# ---------------------------------------------------------------------------


def _read_bytes(path: Path, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise EmbedError(f"cannot read {what} '{path}': {exc.strerror or exc}") from None


def read_cargo_package(cargo_toml: Path) -> tuple[str, str]:
    raw = _read_bytes(cargo_toml, "Cargo.toml")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EmbedError(f"Cargo.toml '{cargo_toml}' is not valid UTF-8: {exc}") from None
    match = re.search(r"(?ms)^\[package\]\s*\n(.*?)(?=^\[|\Z)", text)
    if not match:
        raise EmbedError(f"Cargo.toml '{cargo_toml}' has no [package] table")
    section = match.group(1)
    name_match = re.search(r'(?m)^name\s*=\s*"([^"]+)"', section)
    version_match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', section)
    if not name_match or not version_match:
        raise EmbedError(
            f"Cargo.toml '{cargo_toml}' [package] must define name and version"
        )
    return name_match.group(1), version_match.group(1)


def check_manifest_against_cargo(manifest_obj: dict[str, Any], cargo_toml: Path) -> None:
    cargo_name, cargo_version = read_cargo_package(cargo_toml)
    if manifest_obj["name"] != cargo_name:
        raise EmbedError(
            f"manifest name '{manifest_obj['name']}' does not match Cargo package name "
            f"'{cargo_name}' in '{cargo_toml}'"
        )
    if manifest_obj["version"] != cargo_version:
        raise EmbedError(
            f"manifest version '{manifest_obj['version']}' does not match Cargo package version "
            f"'{cargo_version}' in '{cargo_toml}'"
        )


def _check_expected_version(
    manifest_obj: dict[str, Any], expected_version: Optional[str]
) -> None:
    if expected_version is None:
        return
    if manifest_obj["version"] != expected_version:
        raise EmbedError(
            f"manifest version '{manifest_obj['version']}' does not match expected version "
            f"'{expected_version}'"
        )


def _comparable_manifest(manifest_obj: dict[str, Any]) -> dict[str, Any]:
    """Return a copy where optional null fields compare equal to omitted fields."""
    comparable = dict(manifest_obj)
    for key in ("entry", "update"):
        if comparable.get(key) is None:
            comparable.pop(key, None)
    return comparable


# ---------------------------------------------------------------------------
# WASM section framing
# ---------------------------------------------------------------------------


def read_uleb128(
    data: bytes, offset: int, what: str, limit: Optional[int] = None
) -> tuple[int, int]:
    """Read an unsigned 32-bit LEB128 value, bounded by ``limit``."""
    bound = len(data) if limit is None else limit
    result = 0
    shift = 0
    for index in range(5):
        if offset >= bound:
            raise EmbedError(f"truncated {what} at offset {offset}")
        byte = data[offset]
        offset += 1
        if index == 4 and (byte & 0xF0):
            raise EmbedError(f"{what} at offset {offset - 1} overflows a u32")
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, offset
        shift += 7
    raise EmbedError(f"{what} at offset {offset} is longer than 5 bytes")


def encode_uleb128(value: int) -> bytes:
    """Encode an unsigned 32-bit value as minimal LEB128."""
    if not 0 <= value <= 0xFFFFFFFF:
        raise EmbedError(f"value {value} does not fit in a u32")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def parse_wasm_sections(data: bytes) -> list[Section]:
    """Parse and locate every top-level section of a WASM binary."""
    if len(data) < 8:
        raise EmbedError(
            f"not a WASM binary: expected at least 8 bytes, got {len(data)}"
        )
    if data[:4] != WASM_MAGIC:
        raise EmbedError("not a WASM binary: bad magic header")
    version = data[4:8]
    if version not in WASM_VERSIONS:
        raise EmbedError(
            f"unsupported WASM binary version 0x{version.hex()} "
            "(expected a core module or component binary)"
        )

    sections: list[Section] = []
    offset = 8
    while offset < len(data):
        start = offset
        section_id = data[offset]
        offset += 1
        size, offset = read_uleb128(data, offset, f"section size at offset {start}")
        payload_start = offset
        end = payload_start + size
        if end > len(data):
            raise EmbedError(
                f"truncated WASM section at offset {start}: declared size {size}, "
                f"only {len(data) - payload_start} bytes remain"
            )
        name: Optional[str] = None
        content_start: Optional[int] = None
        if section_id == 0:
            name_len, name_start = read_uleb128(
                data, payload_start, f"custom section name length at offset {start}", limit=end
            )
            content_start = name_start + name_len
            if content_start > end:
                raise EmbedError(
                    f"custom section at offset {start} has a name longer than its payload"
                )
            try:
                name = data[name_start:content_start].decode("utf-8")
            except UnicodeDecodeError:
                raise EmbedError(
                    f"custom section at offset {start} has a non-UTF-8 name"
                ) from None
        sections.append(
            Section(
                section_id=section_id,
                start=start,
                end=end,
                payload_start=payload_start,
                name=name,
                content_start=content_start,
            )
        )
        offset = end
    return sections


def build_custom_section(name: str, content: bytes) -> bytes:
    """Build a top-level custom section carrying ``content``."""
    name_bytes = name.encode("utf-8")
    payload = encode_uleb128(len(name_bytes)) + name_bytes + content
    if len(payload) > 0xFFFFFFFF:
        raise EmbedError("custom section payload is too large for a WASM section")
    return b"\x00" + encode_uleb128(len(payload)) + payload


def _scan_manifest_sections(data: bytes) -> tuple[list[Section], list[Section]]:
    sections = parse_wasm_sections(data)
    matches = [
        section
        for section in sections
        if section.section_id == 0 and section.name == MANIFEST_SECTION_NAME
    ]
    return sections, matches


# ---------------------------------------------------------------------------
# Embed / check operations
# ---------------------------------------------------------------------------


def embed_manifest(
    wasm_path: Path,
    manifest_path: Path,
    cargo_toml: Optional[Path] = None,
    expect_version: Optional[str] = None,
) -> tuple[bytes, str, int]:
    """Return ``(result_bytes, action, original_size)`` for embedding a manifest.

    ``action`` is ``"unchanged"``, ``"appended"`` or ``"replaced"``.
    """
    manifest_raw = _read_bytes(manifest_path, "manifest")
    manifest_obj = parse_manifest_bytes(
        manifest_raw, label=f"manifest '{manifest_path}'"
    )
    if cargo_toml is not None:
        check_manifest_against_cargo(manifest_obj, cargo_toml)
    _check_expected_version(manifest_obj, expect_version)
    wasm_data = _read_bytes(wasm_path, "wasm")

    sections, matches = _scan_manifest_sections(wasm_data)
    if len(matches) == 1:
        existing_start = matches[0].content_start
        assert existing_start is not None
        if wasm_data[existing_start : matches[0].end] == manifest_raw:
            return wasm_data, "unchanged", len(wasm_data)

    new_section = build_custom_section(MANIFEST_SECTION_NAME, manifest_raw)
    output = bytearray(wasm_data[:8])
    for section in sections:
        if section.section_id == 0 and section.name == MANIFEST_SECTION_NAME:
            continue
        output += wasm_data[section.start : section.end]
    output += new_section
    result = bytes(output)

    # Verify the section we just wrote before touching the caller's file.
    _, verify_matches = _scan_manifest_sections(result)
    if len(verify_matches) != 1:
        raise EmbedError("internal error: embedded section verification failed")
    verify_start = verify_matches[0].content_start
    assert verify_start is not None
    if result[verify_start : verify_matches[0].end] != manifest_raw:
        raise EmbedError("internal error: embedded manifest content mismatch")

    return result, ("replaced" if matches else "appended"), len(wasm_data)


def check_embedded_manifest(
    wasm_path: Path,
    manifest_path: Optional[Path] = None,
    cargo_toml: Optional[Path] = None,
    expect_version: Optional[str] = None,
) -> tuple[dict[str, Any], bytes]:
    """Verify that ``wasm_path`` embeds a valid ``pmp-manifest`` section."""
    wasm_data = _read_bytes(wasm_path, "wasm")
    _, matches = _scan_manifest_sections(wasm_data)
    if not matches:
        raise EmbedError(
            f"'{wasm_path}' has no '{MANIFEST_SECTION_NAME}' custom section"
        )
    if len(matches) > 1:
        raise EmbedError(
            f"'{wasm_path}' has {len(matches)} '{MANIFEST_SECTION_NAME}' custom sections; expected exactly one"
        )
    content_start = matches[0].content_start
    assert content_start is not None
    embedded_raw = wasm_data[content_start : matches[0].end]
    embedded = parse_manifest_bytes(
        embedded_raw,
        label=f"embedded '{MANIFEST_SECTION_NAME}' in '{wasm_path}'",
    )

    if manifest_path is not None:
        manifest_raw = _read_bytes(manifest_path, "manifest")
        manifest_obj = parse_manifest_bytes(
            manifest_raw, label=f"manifest '{manifest_path}'"
        )
        if _comparable_manifest(embedded) != _comparable_manifest(manifest_obj):
            raise EmbedError(
                f"embedded '{MANIFEST_SECTION_NAME}' in '{wasm_path}' does not match "
                f"manifest '{manifest_path}'"
            )

    if cargo_toml is not None:
        check_manifest_against_cargo(embedded, cargo_toml)
    _check_expected_version(embedded, expect_version)

    return embedded, embedded_raw


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="embed_manifest.py",
        usage=(
            "%(prog)s [--cargo-toml PATH] [--expect-version VERSION] WASM MANIFEST\n"
            "       %(prog)s --check [--cargo-toml PATH] [--expect-version VERSION] WASM [MANIFEST]\n"
            "       %(prog)s --validate MANIFEST [--cargo-toml PATH] [--expect-version VERSION]"
        ),
        description=(
            "Embed a plugin manifest v2 JSON document into a WASM binary as the "
            "top-level 'pmp-manifest' custom section, or verify an existing embedding."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify that WASM already embeds a valid pmp-manifest; with MANIFEST, "
        "also verify the embedded JSON matches it",
    )
    parser.add_argument(
        "--validate",
        metavar="MANIFEST",
        help="only validate a standalone manifest v2 JSON file (no WASM involved)",
    )
    parser.add_argument(
        "--cargo-toml",
        metavar="PATH",
        help="cross-check manifest name/version against a Cargo.toml [package] table",
    )
    parser.add_argument(
        "--expect-version",
        metavar="VERSION",
        help="require the manifest version to equal VERSION (e.g. the release version)",
    )
    parser.add_argument(
        "wasm",
        nargs="?",
        metavar="WASM",
        help="WASM binary to embed into or check",
    )
    parser.add_argument(
        "manifest",
        nargs="?",
        metavar="MANIFEST",
        help="manifest v2 JSON (required when embedding; optional with --check)",
    )
    return parser


def _format_capabilities(manifest_obj: dict[str, Any]) -> str:
    capabilities = manifest_obj["capabilities"]
    return ", ".join(capabilities) if capabilities else "<none>"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.validate is not None:
            if args.check:
                parser.error("--validate cannot be combined with --check")
            if args.wasm is not None or args.manifest is not None:
                parser.error(
                    "--validate takes the manifest path as its argument; do not pass positional paths"
                )
            manifest_path = Path(args.validate)
            raw = _read_bytes(manifest_path, "manifest")
            manifest_obj = parse_manifest_bytes(
                raw, label=f"manifest '{manifest_path}'"
            )
            if args.cargo_toml is not None:
                check_manifest_against_cargo(manifest_obj, Path(args.cargo_toml))
            _check_expected_version(manifest_obj, args.expect_version)
            print(
                f"OK: manifest '{manifest_path}' is valid "
                f"(name={manifest_obj['name']}, version={manifest_obj['version']}, "
                f"capabilities=[{_format_capabilities(manifest_obj)}])"
            )
            return 0

        if args.wasm is None:
            parser.error("WASM path is required (or use --validate MANIFEST)")
        wasm_path = Path(args.wasm)
        cargo_path = Path(args.cargo_toml) if args.cargo_toml is not None else None

        if args.check:
            manifest_path = Path(args.manifest) if args.manifest is not None else None
            embedded, raw = check_embedded_manifest(
                wasm_path, manifest_path, cargo_path, args.expect_version
            )
            if manifest_path is not None:
                print(
                    f"OK: '{wasm_path}' embeds '{MANIFEST_SECTION_NAME}' matching "
                    f"'{manifest_path}' (name={embedded['name']}, "
                    f"version={embedded['version']}, {len(raw)} bytes)"
                )
            else:
                print(
                    f"OK: '{wasm_path}' embeds '{MANIFEST_SECTION_NAME}' "
                    f"(name={embedded['name']}, version={embedded['version']}, "
                    f"{len(raw)} bytes)"
                )
            return 0

        if args.manifest is None:
            parser.error("MANIFEST path is required when embedding (or use --check/--validate)")
        manifest_path = Path(args.manifest)
        result, action, original_size = embed_manifest(
            wasm_path, manifest_path, cargo_path, args.expect_version
        )
        if action == "unchanged":
            print(
                f"OK: '{MANIFEST_SECTION_NAME}' already up to date in '{wasm_path}' "
                f"(no change, {len(result)} bytes)"
            )
            return 0
        try:
            wasm_path.write_bytes(result)
        except OSError as exc:
            raise EmbedError(
                f"cannot write wasm '{wasm_path}': {exc.strerror or exc}"
            ) from None
        verb = "appended" if action == "appended" else "replaced"
        print(
            f"OK: {verb} '{MANIFEST_SECTION_NAME}' in '{wasm_path}' "
            f"({original_size} -> {len(result)} bytes)"
        )
        return 0
    except EmbedError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
