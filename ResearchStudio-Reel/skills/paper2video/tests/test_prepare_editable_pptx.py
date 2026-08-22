from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import ModuleType


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / "scripts" / "prepare_editable_pptx.py"
)


def load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "paper2video_test_prepare_editable_pptx",
        SCRIPT_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def require_module(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise unittest.SkipTest(f"optional test dependency is unavailable: {name}") from exc


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_static_deck(path: Path, *, notes: bool = True) -> None:
    pptx = require_module("pptx")
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    textbox = slide.shapes.add_textbox(914400, 914400, 7315200, 1828800)
    textbox.text = "Editable research result"
    if notes:
        # Canonical protocol writeback is intentionally fail-closed unless the
        # authoring deck already has an Author Notes part to update.
        slide.notes_slide
    presentation.save(path)


def write_script(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "sections": [
                    {
                        "id": "result",
                        "heading": "Result",
                        "text": "The editable result remains aligned with narration.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


class PrepareEditablePptxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_static_deck_is_published_through_editable_protocol(self) -> None:
        editable_pptx = require_module("pptx2video.editable_pptx")
        module = load_module()
        source = self.root / "raw.pptx"
        script = self.root / "script.json"
        output = self.root / "video.pptx"
        report_path = self.root / "publication.json"
        write_static_deck(source)
        write_script(script)
        source_hash = sha256_file(source)

        original_writeback = editable_pptx.write_protocol_to_pptx
        writeback_paths: list[tuple[Path, Path]] = []

        def guarded_writeback(
            source_pptx: Path,
            protocol: dict[str, object],
            output_pptx: Path,
        ) -> dict[str, object]:
            source_path = Path(source_pptx).resolve()
            output_path = Path(output_pptx).resolve()
            writeback_paths.append((source_path, output_path))
            self.assertNotEqual(source_path, output_path)
            return original_writeback(source_pptx, protocol, output_pptx)

        with mock.patch.object(
            editable_pptx,
            "write_protocol_to_pptx",
            guarded_writeback,
        ):
            report = module.prepare(source, script, output, report_path)

        self.assertEqual(source_hash, sha256_file(source))
        self.assertIs(report["passed"], True)
        self.assertEqual(report["strategy"], "static_protocol_bridge")
        self.assertEqual(
            report["protocol_schema_version"],
            "paper2video_editable_pptx.v2",
        )
        self.assertEqual(report["output_sha256"], sha256_file(output))
        self.assertEqual(report["protocol"]["source_pptx"], str(output.resolve()))
        self.assertEqual(
            report["validation"],
            {
                "slide_count": 1,
                "narrated_block_count": 1,
                "canonical_alt_block_count": 1,
                "effect_count": 0,
                "native_effect_count": 0,
                "script_sources": ["author_notes"],
            },
        )
        persisted = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["output_sha256"], sha256_file(output))
        self.assertEqual(len(writeback_paths), 2)

    def test_validation_requires_canonical_alt_text_on_narrated_block(self) -> None:
        module = load_module()
        deck = self.root / "video.pptx"
        deck.write_bytes(b"pptx bytes")
        original_normalizer = module.normalized_transcript
        module.normalized_transcript = lambda _text: "Narration"
        protocol = {
            "schema_version": module.PROTOCOL_SCHEMA,
            "source_sha256": sha256_file(deck),
            "slides": [
                {
                    "section_id": "result",
                    "transcript": "Narration",
                    "notes_part": "ppt/notesSlides/notesSlide1.xml",
                    "blocks": [
                        {
                            "handle": "narrated",
                            "alt_text_handle": "wrong-handle",
                            "transcript": "Narration",
                        },
                        {
                            "handle": "silent",
                            "alt_text_handle": "silent",
                            "transcript": "",
                        },
                    ],
                }
            ],
        }
        try:
            with self.assertRaisesRegex(
                RuntimeError,
                "narration has no canonical Alt Text",
            ):
                module.validate_protocol(
                    protocol,
                    [
                        {
                            "id": "result",
                            "heading": "Result",
                            "text": "Narration",
                        }
                    ],
                    deck,
                )
        finally:
            module.normalized_transcript = original_normalizer

    def test_publication_paths_cannot_overwrite_inputs(self) -> None:
        require_module("pptx2video.editable_pptx")
        module = load_module()
        source = self.root / "raw.pptx"
        script = self.root / "script.json"
        report = self.root / "publication.json"
        write_static_deck(source)
        write_script(script)

        with self.assertRaisesRegex(RuntimeError, "paths must be distinct"):
            module.prepare(source, script, script, report)

    def test_missing_author_notes_fails_without_publishing(self) -> None:
        require_module("pptx2video.editable_pptx")
        module = load_module()
        source = self.root / "raw.pptx"
        script = self.root / "script.json"
        output = self.root / "video.pptx"
        report = self.root / "publication.json"
        write_static_deck(source, notes=False)
        write_script(script)

        with self.assertRaisesRegex(ValueError, "has no Author Notes part"):
            module.prepare(source, script, output, report)

        self.assertFalse(output.exists())
        self.assertFalse(report.exists())


if __name__ == "__main__":
    unittest.main()
