from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
PAPER2REEL_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "paper2reel" / "scripts"
if str(PAPER2REEL_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(PAPER2REEL_SCRIPTS_DIR))

import build_reel_timeline  # noqa: E402
import assets_to_script  # noqa: E402
import notes_to_script  # noqa: E402
import seal_reel_video_qa  # noqa: E402
import section_mapping_contract as contract  # noqa: E402
import build_section_media_from_timeline as timeline_media  # noqa: E402


def canonical(*sections: tuple[str, str, str]) -> list[dict[str, object]]:
    return contract.canonical_section_records(
        {
            "sections": [
                {
                    "id": section_id,
                    "heading": heading,
                    "necessary": text,
                    "audio_script": text,
                }
                for section_id, heading, text in sections
            ]
        }
    )


def script(*sections: dict[str, object]) -> list[dict[str, object]]:
    return contract.script_slide_records({"sections": list(sections)})


def base_timeline(slides: list[dict[str, object]]) -> dict[str, object]:
    timeline_slides = []
    chunks = []
    cursor = 0.0
    for index, slide in enumerate(slides, start=1):
        chunk = {
            "id": f"narrative.s{index:02d}.c01",
            "slide_index": index,
        }
        chunks.append(chunk)
        timeline_slides.append(
            {
                "index": index,
                "id": slide.get("id", f"slide-{index}"),
                "segment": {"start": cursor, "end": cursor + 1.0},
                "chunks": [chunk],
            }
        )
        cursor += 1.0
    return {
        "schema_version": "paper2video_timeline.v1",
        "slides": timeline_slides,
        "sections": [
            {
                "id": "narrative",
                "slide_indices": list(range(1, len(slides) + 1)),
            }
        ],
        "chunks": chunks,
    }


class SectionMappingDerivationTests(unittest.TestCase):
    def test_assets_script_emits_explicit_canonical_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            meta = bundle / "assets" / "meta"
            meta.mkdir(parents=True)
            (meta / "narration.json").write_text(
                json.dumps(
                    {
                        "sections": [
                            {"id": "method", "heading": "Method", "text": "A clear method."}
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (meta / "sections.json").write_text(
                json.dumps({"sections": [{"id": "method", "heading": "Method"}]}),
                encoding="utf-8",
            )
            out = Path(tmp) / "script.json"
            argv = [
                "assets_to_script.py",
                str(bundle),
                "--out", str(out),
                "--no-notes",
                "--reel",
            ]
            with patch.object(sys, "argv", argv):
                self.assertEqual(0, assets_to_script.main())
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(
                ["method"],
                payload["sections"][0]["canonical_section_ids"],
            )

    def test_standalone_assets_script_output_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            meta = bundle / "assets" / "meta"
            meta.mkdir(parents=True)
            (meta / "narration.json").write_text(
                json.dumps({"sections": [{"id": "method", "text": "A clear method."}]}),
                encoding="utf-8",
            )
            (meta / "sections.json").write_text(
                json.dumps({"sections": [{"id": "method"}]}),
                encoding="utf-8",
            )
            out = Path(tmp) / "script.json"
            with patch.object(
                sys,
                "argv",
                ["assets_to_script.py", str(bundle), "--out", str(out), "--no-notes"],
            ):
                self.assertEqual(0, assets_to_script.main())
            self.assertNotIn(
                "canonical_section_ids",
                json.loads(out.read_text(encoding="utf-8"))["sections"][0],
            )

    def test_noncanonical_slide_ids_succeed_with_explicit_metadata(self) -> None:
        canonical_sections = canonical(
            ("method", "Method", "Architecture and algorithm."),
            ("key-result", "Key Result", "Accuracy and performance."),
        )
        slides = script(
            {
                "id": "creative-a",
                "text": "Intentionally terse.",
                "canonical_section_ids": ["method"],
            },
            {
                "id": "creative-b",
                "text": "Intentionally terse.",
                "canonical_section_ids": ["key-result"],
            },
        )
        mapping, report = contract.derive_section_mapping(canonical_sections, slides)
        self.assertEqual({"method": [1], "key-result": [2]}, mapping)
        self.assertTrue(
            all(section["method"] == "declared_canonical_ids" for section in report["sections"])
        )

    def test_low_confidence_mapping_is_a_targeted_blocker(self) -> None:
        canonical_sections = canonical(
            ("method", "Method", "A graph neural architecture optimizes a constrained objective."),
        )
        slides = script(
            {
                "id": "creative",
                "heading": "Our Method and Results",
                "text": "A graph neural architecture optimizes a constrained objective.",
            }
        )
        with self.assertRaisesRegex(
            contract.SectionMappingError,
            "no explicit slide identity.*canonical_section_ids.*section_slide_map",
        ):
            contract.derive_section_mapping(canonical_sections, slides)

    def test_authoritative_script_conflict_with_stale_map_is_rejected(self) -> None:
        canonical_sections = canonical(("method", "Method", "Architecture."))
        slides = script(
            {"id": "P01", "text": "Title"},
            {"id": "P02", "text": "Method", "canonical_section_ids": ["method"]},
        )
        with self.assertRaisesRegex(contract.SectionMappingError, "conflicts.*authoritative"):
            contract.derive_section_mapping(
                canonical_sections,
                slides,
                existing_mapping={"method": [1]},
            )

    def test_normalized_key_collision_and_legacy_scalar_map_are_rejected(self) -> None:
        slides = script({"id": "P01", "text": "one"}, {"id": "P02", "text": "two"})
        with self.assertRaisesRegex(contract.SectionMappingError, "collide after normalization"):
            contract.normalize_existing_mapping(
                {"key_result": ["P01"], "key-result": ["P02"]},
                slides,
                allowed_section_ids={"key-result"},
            )
        with self.assertRaisesRegex(contract.SectionMappingError, "Migrate.*grouped form"):
            contract.normalize_existing_mapping({"P01": "method", "method": [2]}, slides)

    def test_extra_map_sections_are_explicitly_ignored(self) -> None:
        canonical_sections = canonical(("method", "Method", "Architecture."))
        slides = script(
            {"id": "P01", "text": "Title"},
            {"id": "P02", "text": "Method", "canonical_section_ids": ["method"]},
        )
        mapping, report = contract.derive_section_mapping(
            canonical_sections,
            slides,
            existing_mapping={"title": [1], "method": [2]},
        )
        self.assertEqual({"method": [2]}, mapping)
        self.assertEqual(["title"], report["ignored_extra_section_ids"])
        raw_mapping = {
            "unused": ["P99"],
            "unused value": "legacy-scalar",
            "unused_value": {"malformed": True},
            "!!!": False,
            "method": ["P02"],
        }
        filtered = contract.normalize_existing_mapping(
            raw_mapping,
            slides,
            allowed_section_ids={"method"},
        )
        mapping, report = contract.derive_section_mapping(
            canonical_sections,
            slides,
            existing_mapping=filtered,
            ignored_extra_section_ids=sorted(
                set(contract.normalized_mapping_key_ids(raw_mapping, {"method"}))
                - {"method"}
            ),
        )
        self.assertEqual({"method": [2]}, mapping)
        self.assertEqual(
            ["unused", "unused-value"],
            report["ignored_extra_section_ids"],
        )

    def test_noncontiguous_explicit_mapping_is_rejected(self) -> None:
        slides = script(
            {"id": "one", "text": "one"},
            {"id": "two", "text": "two"},
            {"id": "three", "text": "three"},
        )
        with self.assertRaisesRegex(contract.SectionMappingError, "continuous slide range"):
            contract.normalize_existing_mapping({"method": [1, 3]}, slides)

    def test_noncontiguous_timeline_mapping_is_rejected(self) -> None:
        timeline = base_timeline(script(
            {"id": "one", "text": "one"},
            {"id": "two", "text": "two"},
            {"id": "three", "text": "three"},
        ))
        timeline["sections"] = [{"id": "method", "slide_indices": [1, 3]}]
        self.assertEqual(
            {"method": "slide indices must form one continuous range"},
            contract.invalid_timeline_sections(timeline, ["method"]),
        )

    def test_normalized_timeline_section_collision_is_rejected(self) -> None:
        timeline = base_timeline(script({"id": "P01", "text": "one"}))
        timeline["sections"] = [
            {"id": "key_result", "slide_indices": [1]},
            {"id": "key-result", "slide_indices": [1]},
        ]
        invalid = contract.invalid_timeline_sections(timeline, ["key-result"])
        self.assertIn("__timeline_sections__", invalid)
        self.assertIn("collide after normalization", invalid["__timeline_sections__"])

    def test_reel_assets_subset_and_auto_mode_fail_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            meta = bundle / "assets" / "meta"
            meta.mkdir(parents=True)
            sections = [
                {"id": "method", "text": "A complete method narration."},
                {"id": "key-result", "text": "A complete result narration."},
            ]
            (meta / "narration.json").write_text(
                json.dumps({"sections": sections}), encoding="utf-8"
            )
            (meta / "sections.json").write_text(
                json.dumps({"sections": sections}), encoding="utf-8"
            )
            out = Path(tmp) / "script.json"
            with patch.object(
                sys,
                "argv",
                [
                    "assets_to_script.py", str(bundle), "--reel", "--ids", "method",
                    "--out", str(out), "--no-notes",
                ],
            ), self.assertRaisesRegex(SystemExit, "do not cover every canonical"):
                assets_to_script.main()
            self.assertFalse(out.exists())
            with patch.object(
                sys,
                "argv",
                [
                    "assets_to_script.py", str(bundle), "--reel",
                    "--duration-section-mode", "auto", "--out", str(out), "--no-notes",
                ],
            ), self.assertRaisesRegex(SystemExit, "rejects --duration-section-mode auto"):
                assets_to_script.main()
            self.assertFalse(out.exists())

    def test_final_fourteen_slide_p01_plan_preserves_continuous_overlaps(self) -> None:
        canonical_ids = [
            "problem", "motivation", "contribution", "method",
            "dataset-benchmark", "key-result", "ablation-study",
            "headline-numbers", "takeaway",
        ]
        explicit_map = {
            "title": ["P01"],
            "problem": ["P02", "P03"],
            "motivation": ["P03", "P04"],
            "contribution": ["P05"],
            "method": ["P05", "P06", "P07"],
            "dataset-benchmark": ["P08", "P09"],
            "key-result": ["P10", "P11"],
            "ablation-study": ["P11", "P12"],
            "headline-numbers": ["P10", "P11", "P12"],
            "takeaway": ["P13", "P14"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            meta = bundle / "assets" / "meta"
            audio = bundle / "assets" / "audio"
            meta.mkdir(parents=True)
            audio.mkdir(parents=True)
            project = root / "creative"
            notes = project / "notes"
            notes.mkdir(parents=True)
            for index in range(1, 15):
                (notes / f"P{index:02d}.md").write_text(
                    f"# Creative page {index}\n\nNarration for creative page {index} is complete.\n",
                    encoding="utf-8",
                )
            sections_path = meta / "sections.json"
            sections_path.write_text(
                json.dumps({"sections": [{"id": section_id} for section_id in canonical_ids]}),
                encoding="utf-8",
            )
            map_path = meta / "section_slide_map.json"
            map_path.write_text(json.dumps(explicit_map), encoding="utf-8")
            script_path = audio / "script.json"
            argv = [
                "notes_to_script.py", str(project), "--out", str(script_path),
                "--reel-canonical-sections", str(sections_path),
                "--reel-section-map", str(map_path),
            ]
            with patch.object(sys, "argv", argv):
                self.assertEqual(0, notes_to_script.main())
            payload = json.loads(script_path.read_text(encoding="utf-8"))
            self.assertEqual(14, len(payload["sections"]))
            self.assertEqual([], payload["sections"][0]["canonical_section_ids"])
            self.assertEqual(
                ["problem", "motivation"],
                payload["sections"][2]["canonical_section_ids"],
            )
            self.assertEqual(
                ["contribution", "method"],
                payload["sections"][4]["canonical_section_ids"],
            )
            validate_argv = [
                "build_reel_timeline.py", "--validate-only",
                "--canonical-sections", str(sections_path),
                "--script-json", str(script_path), "--map-out", str(map_path),
            ]
            with patch.object(sys, "argv", validate_argv), patch.object(
                build_reel_timeline.subprocess,
                "run",
                side_effect=AssertionError("validate-only must not invoke pptx2video"),
            ):
                self.assertEqual(0, build_reel_timeline.main())

            duration_path = meta / "video_duration_report.json"
            duration_path.write_text("{}", encoding="utf-8")
            timeline_path = meta / "timeline.json"
            mapping_report_path = meta / "section_mapping_report.json"

            def fake_external(
                command: list[str],
                check: bool,
                timeout: float,
            ) -> argparse.Namespace:
                self.assertFalse(check)
                self.assertEqual(120.0, timeout)
                external_map = Path(command[command.index("--section-map") + 1])
                self.assertNotIn("title", json.loads(external_map.read_text(encoding="utf-8")))
                external_out = Path(command[command.index("--out") + 1])
                timeline = base_timeline(contract.script_slide_records(payload))
                timeline["resources"] = {"section_map": str(external_map)}
                external_out.write_text(json.dumps(timeline), encoding="utf-8")
                return argparse.Namespace(returncode=0)

            build_argv = [
                "build_reel_timeline.py",
                "--canonical-sections", str(sections_path),
                "--script-json", str(script_path),
                "--duration-report", str(duration_path),
                "--map-out", str(map_path),
                "--mapping-report-out", str(mapping_report_path),
                "--out", str(timeline_path),
            ]
            with patch.object(sys, "argv", build_argv), patch.object(
                build_reel_timeline.subprocess,
                "run",
                side_effect=fake_external,
            ):
                self.assertEqual(0, build_reel_timeline.main())
            self.assertEqual(canonical_ids, list(json.loads(map_path.read_text())))

            qa_path = meta / "reports" / "video_qa_report.json"
            contract.write_json_atomic(
                qa_path,
                {
                    "schema_version": "paper2video_qa.v1",
                    "created_at": contract.utc_now(),
                    "passed": True,
                    "counts": {"error": 0, "warning": 0, "info": 0},
                    "options": {
                        "strict": True,
                        "fail_on_warning": True,
                        "require_timeline": True,
                    },
                    "inputs": {
                        "script_json": str(script_path.resolve()),
                        "timeline": str(timeline_path.resolve()),
                    },
                    "timeline": {"checked": True},
                    "findings": [],
                },
            )
            contract.seal_video_qa_acceptance(bundle)
            self.assertTrue(contract.validate_video_qa_acceptance(bundle))

            viewer = root / "viewer"
            viewer.mkdir()
            alignment_path = viewer / "content_alignment.json"
            alignment_path.write_text(
                json.dumps(
                    {
                        "sections": [{"id": section_id} for section_id in canonical_ids],
                        "slides": [
                            {"index": index, "id": f"P{index:02d}"}
                            for index in range(1, 15)
                        ],
                    }
                ),
                encoding="utf-8",
            )
            media_argv = [
                "build_section_media_from_timeline.py",
                "--viewer-dir", str(viewer),
                "--timeline", str(timeline_path),
                "--video", str(bundle / "video_no_subtitles.mp4"),
                "--skip-media",
            ]
            with patch.object(sys, "argv", media_argv):
                self.assertEqual(0, timeline_media.main())
            aligned = {
                section["id"]: section["slide_indices"]
                for section in json.loads(alignment_path.read_text())["sections"]
            }
            self.assertEqual([2, 3], aligned["problem"])
            self.assertEqual([3, 4], aligned["motivation"])
            self.assertEqual([10, 11, 12], aligned["headline-numbers"])

    def test_final_reel_script_rejects_any_short_p01_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "creative"
            notes = project / "notes"
            notes.mkdir(parents=True)
            (notes / "P01.md").write_text("# Title\n", encoding="utf-8")
            (notes / "P02.md").write_text(
                "# Method\n\nThis page has complete narration.\n",
                encoding="utf-8",
            )
            sections_path = root / "sections.json"
            sections_path.write_text(
                json.dumps({"sections": [{"id": "method"}]}),
                encoding="utf-8",
            )
            map_path = root / "section_slide_map.json"
            map_path.write_text(
                json.dumps({"title": ["P01"], "method": ["P02"]}),
                encoding="utf-8",
            )
            out = root / "script.json"
            argv = [
                "notes_to_script.py", str(project), "--out", str(out),
                "--reel-canonical-sections", str(sections_path),
                "--reel-section-map", str(map_path),
            ]
            with patch.object(sys, "argv", argv), self.assertRaisesRegex(
                SystemExit,
                "cannot skip.*P01",
            ):
                notes_to_script.main()
            self.assertFalse(out.exists())


class SectionMappingReceiptTests(unittest.TestCase):
    def _write_bundle(self, root: Path) -> tuple[Path, dict[str, object]]:
        bundle = root / "bundle"
        meta = bundle / "assets" / "meta"
        audio = bundle / "assets" / "audio"
        meta.mkdir(parents=True)
        audio.mkdir(parents=True)
        sections_payload = {
            "sections": [
                {"id": "method", "heading": "Method", "necessary": "Architecture pipeline"},
                {"id": "key-result", "heading": "Key Result", "necessary": "Accuracy result"},
            ]
        }
        script_payload = {
            "sections": [
                {
                    "id": "creative-a",
                    "text": "Architecture pipeline",
                    "canonical_section_ids": ["method"],
                },
                {
                    "id": "creative-b",
                    "text": "Accuracy result",
                    "canonical_section_ids": ["key-result"],
                },
            ]
        }
        (meta / "sections.json").write_text(json.dumps(sections_payload), encoding="utf-8")
        (audio / "script.json").write_text(json.dumps(script_payload), encoding="utf-8")
        canonical_sections = contract.canonical_section_records(sections_payload)
        slides = contract.script_slide_records(script_payload)
        mapping, report = contract.derive_section_mapping(canonical_sections, slides)
        timeline = contract.apply_mapping_to_timeline(
            base_timeline(slides),
            mapping,
            ["method", "key-result"],
            mapping_report=report,
        )
        report["timeline_sha256"] = contract.json_digest(timeline)
        report["sealed_at"] = "2026-08-22T00:00:00Z"
        contract.write_json_atomic(meta / "section_slide_map.json", mapping)
        contract.write_json_atomic(meta / "section_mapping_report.json", report)
        contract.write_json_atomic(meta / "timeline.json", timeline)
        return bundle, timeline

    def _write_passed_qa(
        self,
        bundle: Path,
        *,
        findings: list[dict[str, object]] | None = None,
        extra_inputs: dict[str, str] | None = None,
    ) -> Path:
        report_path = bundle / "assets" / "meta" / "reports" / "video_qa_report.json"
        findings = findings or []
        counts = {
            severity: sum(1 for finding in findings if finding.get("severity") == severity)
            for severity in ("error", "warning", "info")
        }
        inputs = {
            "timeline": str((bundle / "assets" / "meta" / "timeline.json").resolve()),
        }
        inputs.update(extra_inputs or {})
        contract.write_json_atomic(
            report_path,
            {
                "schema_version": "paper2video_qa.v1",
                "created_at": "2026-08-22T00:00:00Z",
                "passed": True,
                "counts": counts,
                "options": {
                    "strict": True,
                    "fail_on_warning": True,
                    "require_timeline": True,
                },
                "inputs": inputs,
                "timeline": {"checked": True},
                "findings": findings,
            },
        )
        return report_path

    def test_reel_validation_is_read_only_so_video_qa_timeline_stays_current(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            before = (bundle / "assets" / "meta" / "timeline.json").read_bytes()
            report = contract.validate_bundle_mapping_receipt(bundle)
            after = (bundle / "assets" / "meta" / "timeline.json").read_bytes()
            self.assertEqual(before, after)
            self.assertEqual(["method", "key-result"], report["canonical_section_ids"])

    def test_timeline_change_after_seal_is_rejected_as_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, timeline = self._write_bundle(Path(tmp))
            timeline["slides"][0]["segment"]["end"] = 99.0
            contract.write_json_atomic(bundle / "assets" / "meta" / "timeline.json", timeline)
            with self.assertRaisesRegex(contract.SectionMappingError, "changed after.*sealed"):
                contract.validate_bundle_mapping_receipt(bundle)

    def test_video_qa_acceptance_is_created_only_after_qa_and_detects_stale_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            report_path = self._write_passed_qa(bundle)
            receipt = contract.seal_video_qa_acceptance(bundle)
            self.assertEqual(
                receipt,
                contract.validate_video_qa_acceptance(bundle),
            )
            qa_report = json.loads(report_path.read_text(encoding="utf-8"))
            qa_report["created_at"] = "2026-08-22T00:01:00Z"
            contract.write_json_atomic(report_path, qa_report)
            with self.assertRaisesRegex(contract.SectionMappingError, "stale.*video_qa_report"):
                contract.validate_video_qa_acceptance(bundle)

    def test_failed_video_qa_cannot_be_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            report_path = self._write_passed_qa(bundle)
            qa_report = json.loads(report_path.read_text(encoding="utf-8"))
            qa_report["passed"] = False
            qa_report["counts"]["error"] = 1
            qa_report["findings"] = [
                {"severity": "error", "code": "broken_video", "message": "broken"}
            ]
            contract.write_json_atomic(report_path, qa_report)
            with self.assertRaisesRegex(contract.SectionMappingError, "did not pass"):
                contract.seal_video_qa_acceptance(bundle)

    def test_video_qa_must_run_after_timeline_is_sealed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            report_path = self._write_passed_qa(bundle)
            qa_report = json.loads(report_path.read_text(encoding="utf-8"))
            qa_report["created_at"] = "2026-08-21T23:59:59Z"
            contract.write_json_atomic(report_path, qa_report)
            with self.assertRaisesRegex(contract.SectionMappingError, "predates the sealed timeline"):
                contract.seal_video_qa_acceptance(bundle)

    def test_only_documented_nonblocking_video_qa_warning_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(
                bundle,
                findings=[
                    {
                        "severity": "warning",
                        "code": "audio_extra_files",
                        "message": "unreferenced debug audio",
                    }
                ],
            )
            receipt = contract.seal_video_qa_acceptance(bundle)
            self.assertEqual(receipt, contract.validate_video_qa_acceptance(bundle))

    def test_blocking_warning_and_count_mismatch_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            report_path = self._write_passed_qa(
                bundle,
                findings=[
                    {"severity": "warning", "code": "bad_geometry", "message": "bad"}
                ],
            )
            with self.assertRaisesRegex(contract.SectionMappingError, "passed flag disagrees"):
                contract.seal_video_qa_acceptance(bundle)
            qa_report = json.loads(report_path.read_text(encoding="utf-8"))
            qa_report["findings"][0]["code"] = "audio_extra_files"
            qa_report["counts"]["warning"] = 0
            contract.write_json_atomic(report_path, qa_report)
            with self.assertRaisesRegex(contract.SectionMappingError, "counts disagree"):
                contract.seal_video_qa_acceptance(bundle)

    def test_acceptance_binds_every_qa_input_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            video = bundle / "video.mp4"
            video.write_bytes(b"accepted-video")
            self._write_passed_qa(
                bundle,
                extra_inputs={"mp4": str(video.resolve())},
            )
            contract.seal_video_qa_acceptance(bundle)
            video.write_bytes(b"replaced-video")
            with self.assertRaisesRegex(contract.SectionMappingError, "media/input artifact changed"):
                contract.validate_video_qa_acceptance(bundle)

    def test_acceptance_binds_exact_raw_map_bytes_including_title_extra(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(bundle)
            receipt = contract.seal_video_qa_acceptance(bundle)
            map_path = bundle / "assets" / "meta" / "section_slide_map.json"
            self.assertEqual(
                contract.file_digest(map_path),
                receipt["section_slide_map_sha256"],
            )
            raw = json.loads(map_path.read_text(encoding="utf-8"))
            raw["title"] = [2]
            contract.write_json_atomic(map_path, raw)
            with self.assertRaisesRegex(
                contract.SectionMappingError,
                "section_slide_map_sha256",
            ):
                contract.validate_video_qa_acceptance(bundle)

    def test_acceptance_binds_host_authority_release_but_standalone_stays_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(bundle)
            receipt = contract.seal_video_qa_acceptance(bundle)
            self.assertNotIn("authority_release_id", receipt)
            self.assertEqual(receipt, contract.validate_video_qa_acceptance(bundle))

        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(bundle)
            with patch.dict(
                "os.environ",
                {contract.AUTHORITY_RELEASE_ENV: "reviewed-release.v1"},
            ):
                receipt = contract.seal_video_qa_acceptance(bundle)
                self.assertEqual("reviewed-release.v1", receipt["authority_release_id"])
                self.assertEqual(receipt, contract.validate_video_qa_acceptance(bundle))
            with patch.dict(
                "os.environ",
                {contract.AUTHORITY_RELEASE_ENV: "different-release"},
            ), self.assertRaisesRegex(contract.SectionMappingError, "authority_release_id"):
                contract.validate_video_qa_acceptance(bundle)

    def test_viewer_map_has_only_canonical_keys_and_deterministic_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(bundle)
            contract.seal_video_qa_acceptance(bundle)
            self.assertEqual(
                {
                    "title": [1, 2],
                    "method": [1],
                    "key-result": [2],
                },
                contract.canonical_viewer_section_map(bundle),
            )

    def test_validate_only_cli_rechecks_without_rewriting_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, _timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(bundle)
            acceptance = bundle / "assets" / "meta" / "reports" / "video_qa_acceptance.json"
            contract.seal_video_qa_acceptance(bundle, out_path=acceptance)
            before = acceptance.read_bytes()
            argv = [
                "seal_reel_video_qa.py",
                str(bundle),
                "--validate-only",
                "--out",
                str(acceptance),
            ]
            with patch.object(sys, "argv", argv):
                self.assertEqual(0, seal_reel_video_qa.main())
            self.assertEqual(before, acceptance.read_bytes())

    def test_qa_input_outside_bundle_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, _timeline = self._write_bundle(root)
            escaped = root / "outside.mp4"
            escaped.write_bytes(b"outside")
            self._write_passed_qa(
                bundle,
                extra_inputs={"mp4": str(escaped.resolve())},
            )
            with self.assertRaisesRegex(contract.SectionMappingError, "escapes the Reel bundle"):
                contract.seal_video_qa_acceptance(bundle)

    def test_same_second_timeline_reseal_cannot_reuse_old_qa(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle, timeline = self._write_bundle(Path(tmp))
            self._write_passed_qa(bundle)
            meta = bundle / "assets" / "meta"
            timeline["created_at"] = "changed-within-the-same-second"
            contract.write_json_atomic(meta / "timeline.json", timeline)
            mapping_report = json.loads(
                (meta / "section_mapping_report.json").read_text(encoding="utf-8")
            )
            mapping_report["timeline_sha256"] = contract.json_digest(timeline)
            mapping_report["sealed_at"] = "2026-08-22T00:00:00Z"
            contract.write_json_atomic(meta / "section_mapping_report.json", mapping_report)
            with self.assertRaisesRegex(contract.SectionMappingError, "not newer than"):
                contract.seal_video_qa_acceptance(bundle)


class TimelineWrapperTests(unittest.TestCase):
    def test_map_exists_before_external_builder_and_result_is_sealed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sections_path = root / "sections.json"
            script_path = root / "script.json"
            duration_path = root / "duration.json"
            map_path = root / "section_slide_map.json"
            report_path = root / "section_mapping_report.json"
            out_path = root / "timeline.json"
            sections_path.write_text(
                json.dumps({"sections": [{"id": "method", "heading": "Method"}]}),
                encoding="utf-8",
            )
            script_payload = {
                "sections": [
                    {
                        "id": "creative",
                        "text": "A method",
                        "canonical_section_ids": ["method"],
                    }
                ]
            }
            script_path.write_text(json.dumps(script_payload), encoding="utf-8")
            duration_path.write_text("{}", encoding="utf-8")

            def fake_run(
                command: list[str],
                check: bool,
                timeout: float,
            ) -> argparse.Namespace:
                self.assertFalse(check)
                self.assertEqual(120.0, timeout)
                self.assertIn("--section-map", command)
                external_map = Path(command[command.index("--section-map") + 1])
                self.assertTrue(external_map.is_file(), "map must exist before external builder starts")
                self.assertEqual({"method": [1]}, json.loads(external_map.read_text()))
                external_out = Path(command[command.index("--out") + 1])
                timeline = base_timeline(contract.script_slide_records(script_payload))
                timeline["resources"] = {"section_map": str(external_map)}
                external_out.write_text(json.dumps(timeline), encoding="utf-8")
                return argparse.Namespace(returncode=0)

            argv = [
                "build_reel_timeline.py",
                "--canonical-sections", str(sections_path),
                "--script-json", str(script_path),
                "--duration-report", str(duration_path),
                "--map-out", str(map_path),
                "--mapping-report-out", str(report_path),
                "--out", str(out_path),
            ]
            with patch.object(sys, "argv", argv), patch.object(
                build_reel_timeline.subprocess,
                "run",
                side_effect=fake_run,
            ):
                self.assertEqual(0, build_reel_timeline.main())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            timeline = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(contract.json_digest(timeline), report["timeline_sha256"])
            self.assertEqual(["method"], timeline["slides"][0]["canonical_section_ids"])
            self.assertEqual(str(map_path.resolve()), timeline["resources"]["section_map"])

    def test_external_failure_does_not_replace_previous_timeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sections_path = root / "sections.json"
            script_path = root / "script.json"
            duration_path = root / "duration.json"
            out_path = root / "timeline.json"
            map_path = root / "map.json"
            report_path = root / "report.json"
            sections_path.write_text(
                json.dumps({"sections": [{"id": "method"}]}),
                encoding="utf-8",
            )
            script_path.write_text(
                json.dumps(
                    {
                        "sections": [
                            {
                                "id": "creative",
                                "text": "method",
                                "canonical_section_ids": ["method"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            duration_path.write_text("{}", encoding="utf-8")
            map_path.write_text('{"previous":[1]}\n', encoding="utf-8")
            report_path.write_text('{"previous":true}\n', encoding="utf-8")
            out_path.write_text('{"previous":true}\n', encoding="utf-8")
            previous_map = map_path.read_bytes()
            previous_report = report_path.read_bytes()
            previous = out_path.read_bytes()
            argv = [
                "build_reel_timeline.py",
                "--canonical-sections", str(sections_path),
                "--script-json", str(script_path),
                "--duration-report", str(duration_path),
                "--map-out", str(map_path),
                "--mapping-report-out", str(report_path),
                "--out", str(out_path),
            ]
            with patch.object(sys, "argv", argv), patch.object(
                build_reel_timeline.subprocess,
                "run",
                return_value=argparse.Namespace(returncode=17),
            ), self.assertRaisesRegex(
                contract.SectionMappingError,
                "previous final timeline was left untouched",
            ):
                build_reel_timeline.main()
            self.assertEqual(previous_map, map_path.read_bytes())
            self.assertEqual(previous_report, report_path.read_bytes())
            self.assertEqual(previous, out_path.read_bytes())
            with patch.object(sys, "argv", argv), patch.object(
                build_reel_timeline.subprocess,
                "run",
                side_effect=build_reel_timeline.subprocess.TimeoutExpired(
                    cmd=["pptx2video"],
                    timeout=120,
                ),
            ), self.assertRaisesRegex(
                contract.SectionMappingError,
                "timed out.*previous final timeline was left untouched",
            ):
                build_reel_timeline.main()
            self.assertEqual(previous_map, map_path.read_bytes())
            self.assertEqual(previous_report, report_path.read_bytes())
            self.assertEqual(previous, out_path.read_bytes())


if __name__ == "__main__":
    unittest.main()
