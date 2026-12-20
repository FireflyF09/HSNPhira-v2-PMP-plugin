#!/usr/bin/env python3
"""Self-tests for scripts/embed_manifest.py using synthetic WASM binaries.

Run from anywhere with::

    python3 scripts/test_embed_manifest.py

The tests use an independent section reader (not the module under test) to
verify that the appended ``pmp-manifest`` custom section can be parsed back and
matches the source manifest byte-for-byte.  No Rust/wasm toolchain is required.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
SCRIPT = SCRIPT_DIR / "embed_manifest.py"
REPO_MANIFEST = REPO_ROOT / "deploy" / "hsnphira-v2-pmp-plugin.manifest.json"
REPO_CARGO_TOML = REPO_ROOT / "plugin" / "Cargo.toml"

sys.path.insert(0, str(SCRIPT_DIR))
import embed_manifest as em  # noqa: E402

CORE_HEADER = b"\x00asm\x01\x00\x00\x00"
COMPONENT_HEADER = b"\x00asm\x0d\x00\x01\x00"
MANIFEST_SECTION_NAME = "pmp-manifest"


# ---------------------------------------------------------------------------
# Independent binary helpers (deliberately do not call embed_manifest)
# ---------------------------------------------------------------------------


def uleb_encode(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def uleb_decode(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def raw_section(section_id: int, payload: bytes) -> bytes:
    return bytes([section_id]) + uleb_encode(len(payload)) + payload


def raw_custom_section(name: str, content: bytes) -> bytes:
    name_bytes = name.encode("utf-8")
    return raw_section(0, uleb_encode(len(name_bytes)) + name_bytes + content)


def read_sections(data: bytes) -> list[tuple[int, bytes]]:
    """Independent top-level section reader; asserts the framing is valid."""
    assert data[:4] == b"\x00asm", "bad magic"
    pos = 8
    sections: list[tuple[int, bytes]] = []
    while pos < len(data):
        section_id = data[pos]
        pos += 1
        size, pos = uleb_decode(data, pos)
        payload = data[pos : pos + size]
        assert len(payload) == size, "truncated section"
        pos += size
        sections.append((section_id, payload))
    assert pos == len(data), "trailing bytes"
    return sections


def read_custom_sections(data: bytes, name: str = MANIFEST_SECTION_NAME) -> list[bytes]:
    """Return the contents of every top-level custom section called ``name``."""
    found: list[bytes] = []
    for section_id, payload in read_sections(data):
        if section_id != 0:
            continue
        name_len, pos = uleb_decode(payload, 0)
        custom_name = payload[pos : pos + name_len].decode("utf-8")
        if custom_name == name:
            found.append(payload[pos + name_len :])
    return found


def make_manifest(**overrides):
    manifest = {
        "schema_version": 2,
        "name": "hsnphira-v2-pmp-plugin",
        "version": "0.2.68",
        "api_version": 3,
        "author": "FireflyF09",
        "description": "HSNPhira v2 前端 Web API 插件",
        "capabilities": ["state.read", "http"],
    }
    manifest.update(overrides)
    return manifest


class EmbedManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.wasm_name = "hsnphira-v2-pmp-plugin.wasm"

    # -- helpers ---------------------------------------------------------

    def write_wasm(self, data: bytes, name: str | None = None) -> Path:
        path = self.tmp / (name or self.wasm_name)
        path.write_bytes(data)
        return path

    def write_manifest_obj(self, obj: dict, name: str = "manifest.json") -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def write_manifest_bytes(self, raw: bytes, name: str = "manifest.json") -> Path:
        path = self.tmp / name
        path.write_bytes(raw)
        return path

    def run_cli(self, *args: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *[str(arg) for arg in args]],
            capture_output=True,
            text=True,
            cwd=str(REPO_ROOT),
        )

    def base_component(self) -> bytes:
        return (
            COMPONENT_HEADER
            + raw_custom_section("producers", b"\x00")
            + raw_section(1, b"\x00asm\x01\x00\x00\x00")
        )

    # -- append / read-back ---------------------------------------------

    def test_embed_appends_section_and_independent_reader_reads_it_back(self):
        original = self.base_component()
        wasm = self.write_wasm(original)
        manifest = self.write_manifest_obj(make_manifest())
        manifest_raw = manifest.read_bytes()

        result = self.run_cli(wasm, manifest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("appended", result.stdout)

        updated = wasm.read_bytes()
        self.assertTrue(updated.startswith(original), "existing bytes must be preserved")
        self.assertEqual(updated[:8], original[:8], "header must be preserved")

        embedded = read_custom_sections(updated)
        self.assertEqual(embedded, [manifest_raw], "exactly one manifest, byte-identical")
        self.assertEqual(json.loads(embedded[0]), make_manifest())

        # The new section is appended at the end and keeps other sections intact.
        sections = read_sections(updated)
        self.assertEqual(sections[:-1], read_sections(original))
        self.assertEqual(sections[-1][0], 0)
        blob = sections[-1][1]
        name_len, pos = uleb_decode(blob, 0)
        self.assertEqual(blob[pos : pos + name_len], MANIFEST_SECTION_NAME.encode())

        check = self.run_cli("--check", wasm, manifest)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("OK:", check.stdout)

    def test_embed_handles_multibyte_leb128_section_lengths(self):
        # A long description pushes the section payload past 16383 bytes, forcing
        # a three-byte LEB128 length field.
        manifest = make_manifest(description="x" * 20000)
        raw = self.write_manifest_obj(manifest)
        wasm = self.write_wasm(COMPONENT_HEADER)

        result = self.run_cli(wasm, raw)
        self.assertEqual(result.returncode, 0, result.stderr)

        updated = wasm.read_bytes()
        self.assertGreater(len(updated), 20000)
        self.assertEqual(read_custom_sections(updated), [raw.read_bytes()])
        self.assertEqual(json.loads(read_custom_sections(updated)[0]), manifest)

        check = self.run_cli("--check", wasm, raw)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_embed_accepts_core_module_header(self):
        original = CORE_HEADER + raw_section(1, b"\x00asm\x01\x00\x00\x00")
        wasm = self.write_wasm(original)
        manifest = self.write_manifest_obj(make_manifest())

        result = self.run_cli(wasm, manifest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(wasm.read_bytes().startswith(original))
        self.assertEqual(read_custom_sections(wasm.read_bytes()), [manifest.read_bytes()])

    # -- idempotence / replacement --------------------------------------

    def test_embed_is_idempotent(self):
        wasm = self.write_wasm(self.base_component())
        manifest = self.write_manifest_obj(make_manifest())

        first = self.run_cli(wasm, manifest)
        self.assertEqual(first.returncode, 0, first.stderr)
        after_first = wasm.read_bytes()

        second = self.run_cli(wasm, manifest)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("no change", second.stdout)
        self.assertEqual(wasm.read_bytes(), after_first)
        self.assertEqual(len(read_custom_sections(after_first)), 1)

    def test_embed_replaces_changed_manifest(self):
        wasm = self.write_wasm(self.base_component())
        manifest_a = self.write_manifest_obj(make_manifest(version="0.2.68"), "a.json")
        manifest_b = self.write_manifest_obj(
            make_manifest(version="0.2.69", description="updated"), "b.json"
        )

        self.assertEqual(self.run_cli(wasm, manifest_a).returncode, 0)
        result = self.run_cli(wasm, manifest_b)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("replaced", result.stdout)

        updated = wasm.read_bytes()
        self.assertEqual(read_custom_sections(updated), [manifest_b.read_bytes()])
        self.assertNotIn(manifest_a.read_bytes(), updated)
        self.assertEqual(
            [(sid, payload) for sid, payload in read_sections(updated) if sid != 0],
            [(sid, payload) for sid, payload in read_sections(self.base_component()) if sid != 0],
        )
        self.assertEqual(self.run_cli("--check", wasm, manifest_b).returncode, 0)
        self.assertNotEqual(self.run_cli("--check", wasm, manifest_a).returncode, 0)

    def test_embed_removes_mid_file_and_duplicate_manifest_sections(self):
        manifest_a = self.write_manifest_obj(make_manifest(version="0.2.68"), "a.json")
        manifest_b = self.write_manifest_obj(make_manifest(version="0.2.70"), "b.json")
        a_raw = manifest_a.read_bytes()
        b_raw = manifest_b.read_bytes()

        crafted = (
            COMPONENT_HEADER
            + raw_custom_section(MANIFEST_SECTION_NAME, a_raw)
            + raw_custom_section("producers", b"\x01")
            + raw_custom_section(MANIFEST_SECTION_NAME, a_raw)
            + raw_section(1, b"\x00asm\x01\x00\x00\x00")
            + raw_custom_section("component-name", b"demo")
        )
        wasm = self.write_wasm(crafted)

        result = self.run_cli(wasm, manifest_b)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("replaced", result.stdout)

        updated = wasm.read_bytes()
        self.assertEqual(read_custom_sections(updated), [b_raw])

        # Non-manifest custom sections survive and stay in their original order.
        custom_names = []
        for section_id, payload in read_sections(updated):
            if section_id == 0:
                name_len, pos = uleb_decode(payload, 0)
                custom_names.append(payload[pos : pos + name_len].decode())
        self.assertEqual(custom_names, ["producers", "component-name", MANIFEST_SECTION_NAME])

        # Duplicate sections are rejected by --check until cleaned up by embed.
        duplicate = self.write_wasm(
            COMPONENT_HEADER
            + raw_custom_section(MANIFEST_SECTION_NAME, a_raw)
            + raw_custom_section(MANIFEST_SECTION_NAME, a_raw),
            "duplicate.wasm",
        )
        check_dup = self.run_cli("--check", duplicate)
        self.assertNotEqual(check_dup.returncode, 0)
        self.assertIn("expected exactly one", check_dup.stderr)
        self.assertEqual(len(read_custom_sections(duplicate.read_bytes())), 2)

    # -- --check behaviour ----------------------------------------------

    def test_check_without_manifest_and_mismatch_detection(self):
        wasm = self.write_wasm(self.base_component())
        manifest_a = self.write_manifest_obj(make_manifest(version="0.2.68"), "a.json")
        manifest_b = self.write_manifest_obj(make_manifest(version="0.2.69"), "b.json")
        self.assertEqual(self.run_cli(wasm, manifest_a).returncode, 0)

        plain_check = self.run_cli("--check", wasm)
        self.assertEqual(plain_check.returncode, 0, plain_check.stderr)
        self.assertIn("OK:", plain_check.stdout)

        mismatch = self.run_cli("--check", wasm, manifest_b)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertIn("does not match", mismatch.stderr)

    def test_check_accepts_semantically_equal_manifest_with_different_formatting(self):
        wasm = self.write_wasm(COMPONENT_HEADER)
        compact = self.write_manifest_bytes(
            json.dumps(make_manifest(), ensure_ascii=False).encode("utf-8"), "compact.json"
        )
        pretty = self.write_manifest_obj(make_manifest(), "pretty.json")
        self.assertEqual(self.run_cli(wasm, compact).returncode, 0)

        result = self.run_cli("--check", wasm, pretty)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matching", result.stdout)

    def test_check_missing_section_and_corrupt_embedded_json(self):
        plain = self.write_wasm(self.base_component(), "plain.wasm")
        result = self.run_cli("--check", plain)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no 'pmp-manifest' custom section", result.stderr)

        corrupt = self.write_wasm(
            COMPONENT_HEADER + raw_custom_section(MANIFEST_SECTION_NAME, b"{not json"),
            "corrupt.wasm",
        )
        result = self.run_cli("--check", corrupt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not valid JSON", result.stderr)

        invalid_schema = self.write_wasm(
            COMPONENT_HEADER
            + raw_custom_section(
                MANIFEST_SECTION_NAME, json.dumps(make_manifest(schema_version=1)).encode()
            ),
            "schema.wasm",
        )
        result = self.run_cli("--check", invalid_schema)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("schema_version", result.stderr)

    # -- manifest validation --------------------------------------------

    def test_manifest_validation_rejects_invalid_documents(self):
        valid = json.dumps(make_manifest(), ensure_ascii=False)

        def drop(key: str) -> bytes:
            obj = make_manifest()
            del obj[key]
            return json.dumps(obj, ensure_ascii=False).encode()

        cases: list[tuple[str, bytes]] = [
            ("empty file", b""),
            ("malformed JSON", b"{not json"),
            ("leading BOM", b"\xef\xbb\xbf" + valid.encode()),
            ("non-object", b"[]"),
            ("duplicate key", valid.replace('"name": "hsnphira-v2-pmp-plugin"', '"name": "a", "name": "b"', 1).encode()),
            ("NaN constant", b'{"schema_version": NaN}'),
            ("unknown field", json.dumps(make_manifest(extra="nope")).encode()),
            ("schema_version 1", json.dumps(make_manifest(schema_version=1)).encode()),
            ("schema_version string", json.dumps(make_manifest(schema_version="2")).encode()),
            ("schema_version bool", json.dumps(make_manifest(schema_version=True)).encode()),
            ("api_version 2", json.dumps(make_manifest(api_version=2)).encode()),
            ("api_version string", json.dumps(make_manifest(api_version="3")).encode()),
            ("missing schema_version", drop("schema_version")),
            ("missing name", drop("name")),
            ("missing version", drop("version")),
            ("missing api_version", drop("api_version")),
            ("missing capabilities", drop("capabilities")),
            ("empty name", json.dumps(make_manifest(name="")).encode()),
            ("path name", json.dumps(make_manifest(name="a/b")).encode()),
            ("dot name", json.dumps(make_manifest(name="..")).encode()),
            ("space name", json.dumps(make_manifest(name="bad name")).encode()),
            ("non-ascii name", json.dumps(make_manifest(name="插件")).encode()),
            ("long name", json.dumps(make_manifest(name="a" * 129)).encode()),
            ("numeric name", json.dumps(make_manifest(name=123)).encode()),
            ("empty version", json.dumps(make_manifest(version="")).encode()),
            ("short version", json.dumps(make_manifest(version="1.2")).encode()),
            ("long version", json.dumps(make_manifest(version="1.2.3.4")).encode()),
            ("v prefix version", json.dumps(make_manifest(version="v1.2.3")).encode()),
            ("empty pre-release", json.dumps(make_manifest(version="1.2.3-")).encode()),
            ("empty build", json.dumps(make_manifest(version="1.2.3+")).encode()),
            ("non-numeric version", json.dumps(make_manifest(version="1.2.x")).encode()),
            ("numeric version", json.dumps(make_manifest(version=123)).encode()),
            ("capabilities not list", json.dumps(make_manifest(capabilities="http")).encode()),
            ("capability not string", json.dumps(make_manifest(capabilities=[1])).encode()),
            ("empty capability", json.dumps(make_manifest(capabilities=[""])).encode()),
            ("duplicate capability", json.dumps(make_manifest(capabilities=["http", "http"])).encode()),
            ("unknown capability", json.dumps(make_manifest(capabilities=["fs.read"])).encode()),
            ("bad capability chars", json.dumps(make_manifest(capabilities=["state/read"])).encode()),
            ("long capability", json.dumps(make_manifest(capabilities=["x" * 65])).encode()),
            ("author not string", json.dumps(make_manifest(author=1)).encode()),
            ("description null", json.dumps(make_manifest(description=None)).encode()),
            ("description lone surrogate", json.dumps(make_manifest(description="bad \ud800")).encode()),
            ("author lone surrogate", json.dumps(make_manifest(author="\udfff")).encode()),
            ("name lone surrogate", json.dumps(make_manifest(name="\ud800")).encode()),
            ("entry wrong suffix", json.dumps(make_manifest(entry="plugin.txt")).encode()),
            ("entry with path", json.dumps(make_manifest(entry="dir/plugin.wasm")).encode()),
            ("entry empty", json.dumps(make_manifest(entry="")).encode()),
            ("update not object", json.dumps(make_manifest(update="x")).encode()),
            ("update missing repository", json.dumps(make_manifest(update={})).encode()),
            ("update unknown field", json.dumps(make_manifest(update={"repository": "a/b", "x": 1})).encode()),
            ("update bad repository", json.dumps(make_manifest(update={"repository": "a/b/c"})).encode()),
            ("update dot repository", json.dumps(make_manifest(update={"repository": "../repo"})).encode()),
        ]

        for label, raw in cases:
            with self.subTest(label=label):
                with self.assertRaises(em.EmbedError):
                    em.parse_manifest_bytes(raw)

    def test_manifest_validation_accepts_optional_fields_and_pre_release_versions(self):
        minimal = {
            "schema_version": 2,
            "name": "hsnphira-v2-pmp-plugin",
            "version": "0.2.68",
            "api_version": 3,
            "capabilities": ["state.read", "http"],
        }
        self.assertEqual(em.parse_manifest_bytes(json.dumps(minimal).encode()), minimal)

        full = make_manifest(
            version="1.2.3-beta.2+build.7",
            entry="hsnphira-v2-pmp-plugin.wasm",
            update={"repository": "FireflyF09/HSNPhira-v2-PMP-plugin"},
            capabilities=["state.read", "http"],
        )
        self.assertEqual(em.parse_manifest_bytes(json.dumps(full).encode()), full)

        with_nulls = make_manifest(entry=None, update=None)
        self.assertEqual(em.parse_manifest_bytes(json.dumps(with_nulls).encode()), with_nulls)

        empty_caps = make_manifest(capabilities=[])
        self.assertEqual(em.parse_manifest_bytes(json.dumps(empty_caps).encode()), empty_caps)

    def test_embed_refuses_invalid_manifest_and_leaves_wasm_untouched(self):
        original = self.base_component()
        wasm = self.write_wasm(original)

        bad = self.write_manifest_bytes(b'{"schema_version": 2, "name": "x", "bogus": true}')
        result = self.run_cli(wasm, bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error:", result.stderr)
        self.assertEqual(wasm.read_bytes(), original)

        validate = self.run_cli("--validate", bad)
        self.assertNotEqual(validate.returncode, 0)
        self.assertIn("error:", validate.stderr)

    # -- entry / Cargo.toml cross-checks --------------------------------

    def test_entry_is_schema_validated_but_not_matched_to_target_file_name(self):
        # The host does not compare an embedded manifest's entry with the
        # installed wasm file name (only the sibling-manifest fallback does), so
        # the tooling embeds any schema-valid entry unchanged.
        wasm = self.write_wasm(COMPONENT_HEADER)
        manifest = self.write_manifest_obj(make_manifest(entry="other-name.wasm"), "entry.json")
        result = self.run_cli(wasm, manifest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(read_custom_sections(wasm.read_bytes()), [manifest.read_bytes()])

        check = self.run_cli("--check", wasm, manifest)
        self.assertEqual(check.returncode, 0, check.stderr)

        bad = self.write_manifest_obj(make_manifest(entry="not-wasm.txt"), "bad-entry.json")
        result = self.run_cli(wasm, bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("entry", result.stderr)

    def test_check_treats_optional_null_and_omitted_fields_as_equivalent(self):
        wasm = self.write_wasm(COMPONENT_HEADER)
        embedded_manifest = self.write_manifest_obj(
            make_manifest(entry=None, update=None), "nulls.json"
        )
        provided_manifest = self.write_manifest_obj(make_manifest(), "omitted.json")
        self.assertEqual(self.run_cli(wasm, embedded_manifest).returncode, 0)

        result = self.run_cli("--check", wasm, provided_manifest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matching", result.stdout)

    def test_expect_version_matches_release_version(self):
        wasm = self.write_wasm(COMPONENT_HEADER)
        manifest = self.write_manifest_obj(make_manifest(version="0.2.68"))

        ok = self.run_cli("--validate", manifest, "--expect-version", "0.2.68")
        self.assertEqual(ok.returncode, 0, ok.stderr)

        bad = self.run_cli("--validate", manifest, "--expect-version", "0.2.69")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("does not match expected version", bad.stderr)

        bad_embed = self.run_cli(wasm, manifest, "--expect-version", "0.2.69")
        self.assertNotEqual(bad_embed.returncode, 0)
        self.assertIn("does not match expected version", bad_embed.stderr)
        self.assertEqual(wasm.read_bytes(), COMPONENT_HEADER)

        self.assertEqual(
            self.run_cli(wasm, manifest, "--expect-version", "0.2.68").returncode, 0
        )
        self.assertEqual(
            self.run_cli("--check", wasm, manifest, "--expect-version", "0.2.68").returncode,
            0,
        )
        self.assertEqual(
            self.run_cli("--check", wasm, "--expect-version", "0.2.68").returncode, 0
        )

        bad_check = self.run_cli("--check", wasm, "--expect-version", "0.2.69")
        self.assertNotEqual(bad_check.returncode, 0)
        self.assertIn("does not match expected version", bad_check.stderr)

    def test_cargo_toml_cross_check(self):
        def write_cargo(name: str, version: str) -> Path:
            path = self.tmp / f"Cargo-{name}-{version}.toml"
            path.write_text(
                f'[package]\nname = "{name}"\nversion = "{version}"\nedition = "2021"\n',
                encoding="utf-8",
            )
            return path

        manifest = self.write_manifest_obj(make_manifest())
        wasm = self.write_wasm(COMPONENT_HEADER)

        ok = write_cargo("hsnphira-v2-pmp-plugin", "0.2.68")
        self.assertEqual(
            self.run_cli("--validate", manifest, "--cargo-toml", ok).returncode, 0
        )

        wrong_version = write_cargo("hsnphira-v2-pmp-plugin", "0.2.69")
        result = self.run_cli("--validate", manifest, "--cargo-toml", wrong_version)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match Cargo package version", result.stderr)

        wrong_name = write_cargo("other-plugin", "0.2.68")
        result = self.run_cli("--validate", manifest, "--cargo-toml", wrong_name)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match Cargo package name", result.stderr)

        result = self.run_cli(wasm, manifest, "--cargo-toml", ok)
        self.assertEqual(result.returncode, 0, result.stderr)

        result = self.run_cli("--check", wasm, manifest, "--cargo-toml", ok)
        self.assertEqual(result.returncode, 0, result.stderr)

        result = self.run_cli("--check", wasm, manifest, "--cargo-toml", wrong_version)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match Cargo package version", result.stderr)

    def test_repository_manifest_is_valid_and_matches_cargo_toml(self):
        result = self.run_cli(
            "--validate", REPO_MANIFEST, "--cargo-toml", REPO_CARGO_TOML
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        manifest = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(manifest["name"], "hsnphira-v2-pmp-plugin")
        self.assertEqual(manifest["api_version"], 3)
        self.assertEqual(set(manifest["capabilities"]), {"state.read", "http"})
        self.assertNotIn("entry", manifest)

    # -- malformed WASM -------------------------------------------------

    def test_malformed_wasm_is_rejected(self):
        cases: list[tuple[str, bytes]] = [
            ("empty", b""),
            ("short header", b"\x00asm"),
            ("bad magic", b"notwasm!" + b"\x00" * 16),
            ("unknown version", b"\x00asm\x02\x00\x00\x00"),
            ("truncated section", COMPONENT_HEADER + b"\x00\x10abc"),
            ("empty custom section", COMPONENT_HEADER + b"\x00\x00"),
            ("custom name overruns payload", COMPONENT_HEADER + b"\x00\x02\x05a"),
            ("invalid utf8 custom name", COMPONENT_HEADER + b"\x00\x03\x02\xff\xfe"),
            ("truncated section size", COMPONENT_HEADER + b"\x00\x80"),
            ("overlong section size", COMPONENT_HEADER + b"\x00\x80\x80\x80\x80\x80"),
            ("overflow section size", COMPONENT_HEADER + b"\x00\xff\xff\xff\xff\x1f"),
            ("truncated LEB after section id", COMPONENT_HEADER + b"\x01"),
        ]
        for label, raw in cases:
            with self.subTest(label=label):
                with self.assertRaises(em.EmbedError):
                    em.parse_wasm_sections(raw)

    def test_embed_rejects_non_wasm_without_modifying_it(self):
        original = b"this is not a wasm binary"
        wasm = self.write_wasm(original)
        manifest = self.write_manifest_obj(make_manifest())
        result = self.run_cli(wasm, manifest)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bad magic header", result.stderr)
        self.assertEqual(wasm.read_bytes(), original)

    # -- CLI argument handling ------------------------------------------

    def test_cli_usage_errors(self):
        wasm = self.write_wasm(COMPONENT_HEADER)
        manifest = self.write_manifest_obj(make_manifest())

        self.assertEqual(self.run_cli().returncode, 2)
        self.assertEqual(self.run_cli("--check").returncode, 2)
        self.assertEqual(self.run_cli(wasm).returncode, 2)
        self.assertEqual(self.run_cli("--validate", manifest, "extra").returncode, 2)
        self.assertEqual(self.run_cli("--validate", manifest, "--check").returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
