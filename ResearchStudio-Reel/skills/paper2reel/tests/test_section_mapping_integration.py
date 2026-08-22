from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_reel_from_paper as bootstrap  # noqa: E402
import build_section_media_from_timeline as media  # noqa: E402
import reel_downloads as downloads  # noqa: E402


class ReelSectionMappingIntegrationTests(unittest.TestCase):
    def test_download_manifest_records_authority_only_when_host_sets_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {}, clear=True):
                standalone = downloads.build_download_manifest(
                    bundle_root=root,
                    poster_source=None,
                    video_source=None,
                    blog_source=None,
                    delivery="on_demand",
                )
            self.assertNotIn("authority_release_id", standalone)
            with patch.dict(
                os.environ,
                {downloads.AUTHORITY_RELEASE_ENV: "bfa3730-provenance-v1"},
            ):
                hosted = downloads.build_download_manifest(
                    bundle_root=root,
                    poster_source=None,
                    video_source=None,
                    blog_source=None,
                    delivery="on_demand",
                )
            self.assertEqual(
                "bfa3730-provenance-v1",
                hosted["authority_release_id"],
            )
            hosted["authority_release_id"] = "../writable"
            issues = downloads.validate_download_manifest(
                hosted,
                bundle_root=root,
                require_sources=False,
            )
            self.assertIn(
                "DOWNLOAD_AUTHORITY_RELEASE_INVALID",
                {issue["code"] for issue in issues},
            )

    def test_bootstrap_passes_only_backend_sanitized_map_to_base_viewer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            mapping = root / "sealed_section_slide_map.json"
            mapping.write_text('{"title":[1,2],"method":[2]}', encoding="utf-8")
            command = bootstrap.build_viewer_command(
                bundle,
                root / "staging",
                root / "slides",
                "python3",
                section_slide_map=mapping,
            )
            flag = command.index("--section-slide-map")
            self.assertEqual(str(mapping), command[flag + 1])

    def test_media_rejects_noncontiguous_mapping_before_video_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            viewer = root / "viewer"
            viewer.mkdir()
            (viewer / "content_alignment.json").write_text(
                json.dumps(
                    {
                        "sections": [
                            {"id": "title"},
                            {"id": "method", "slide_indices": [1, 3]},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            timeline = root / "timeline.json"
            timeline.write_text(
                json.dumps(
                    {
                        "sections": [{"id": "method", "slide_indices": [1, 3]}],
                        "slides": [
                            {"index": index, "segment": {"start": index - 1, "end": index}}
                            for index in (1, 2, 3)
                        ],
                    }
                ),
                encoding="utf-8",
            )
            argv = [
                "build_section_media_from_timeline.py",
                "--viewer-dir", str(viewer),
                "--timeline", str(timeline),
                "--video", str(root / "must-not-be-opened.mp4"),
            ]
            with patch.object(sys, "argv", argv), self.assertRaisesRegex(
                SystemExit,
                "continuous range",
            ):
                media.main()

    def test_media_rejects_normalized_timeline_section_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            viewer = root / "viewer"
            viewer.mkdir()
            (viewer / "content_alignment.json").write_text(
                json.dumps({"sections": [{"id": "key-result"}]}),
                encoding="utf-8",
            )
            timeline = root / "timeline.json"
            timeline.write_text(
                json.dumps(
                    {
                        "sections": [
                            {"id": "key_result", "slide_indices": [1]},
                            {"id": "key-result", "slide_indices": [1]},
                        ],
                        "slides": [
                            {"index": 1, "segment": {"start": 0.0, "end": 1.0}}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            argv = [
                "build_section_media_from_timeline.py",
                "--viewer-dir", str(viewer),
                "--timeline", str(timeline),
                "--video", str(root / "must-not-be-opened.mp4"),
            ]
            with patch.object(sys, "argv", argv), self.assertRaisesRegex(
                SystemExit,
                "collide after normalization",
            ):
                media.main()

    def test_timeline_mapping_replaces_stale_viewer_slide_targets(self) -> None:
        section = {
            "slides": [
                {"slide_index": 1, "slide_id": "old", "target": "#slide-1"}
            ]
        }
        media.ensure_slide_targets(
            section,
            [2, 3],
            {
                2: {"index": 2, "id": "new-2"},
                3: {"index": 3, "id": "new-3"},
            },
        )
        self.assertEqual(
            [2, 3],
            [target["slide_index"] for target in section["slides"]],
        )

    def test_media_normalizes_section_lookup_and_never_silently_skips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            viewer = root / "viewer"
            viewer.mkdir()
            alignment_path = viewer / "content_alignment.json"
            alignment_path.write_text(
                json.dumps(
                    {
                        "sections": [{"id": "key_result"}],
                        "slides": [{"index": 1, "id": "P01"}],
                    }
                ),
                encoding="utf-8",
            )
            timeline_path = root / "timeline.json"
            timeline_path.write_text(
                json.dumps(
                    {
                        "actual_seconds": 1.0,
                        "sections": [
                            {
                                "id": "key-result",
                                "slide_indices": [1],
                                "start": 0.0,
                                "end": 1.0,
                            }
                        ],
                        "slides": [
                            {"index": 1, "id": "P01", "segment": {"start": 0.0, "end": 1.0}}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(
                sys,
                "argv",
                [
                    "build_section_media_from_timeline.py",
                    "--viewer-dir", str(viewer),
                    "--timeline", str(timeline_path),
                    "--video", str(root / "video_no_subtitles.mp4"),
                    "--skip-media",
                ],
            ):
                self.assertEqual(0, media.main())
            section = json.loads(alignment_path.read_text(encoding="utf-8"))["sections"][0]
            self.assertEqual([1], section["slide_indices"])
            self.assertTrue(section["clip"].endswith("key_result.mp4"))

    def test_video_status_requires_passed_qa_acceptance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            for relative in (
                "video.mp4", "video_no_subtitles.mp4", "video.pptx",
                "assets/audio/script.json", "assets/meta/timeline.json",
                "assets/captions/video.vtt", "assets/slides/frames/slide-01.png",
            ):
                path = bundle / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")
            with patch.object(
                bootstrap,
                "validate_video_qa_acceptance",
                side_effect=bootstrap.SectionMappingError("acceptance missing"),
            ):
                blocked = bootstrap.video_status(bundle)
            self.assertEqual(bootstrap.STATUS_BLOCKED, blocked.status)
            with patch.object(bootstrap, "validate_video_qa_acceptance", return_value={}):
                passed = bootstrap.video_status(bundle)
            self.assertEqual(bootstrap.STATUS_PASS, passed.status)


if __name__ == "__main__":
    unittest.main()
