#!/usr/bin/env python3
"""Build a Reel-ready timeline through the external pptx2video renderer.

This is a thin orchestration boundary, not a renderer fork. It creates the
ResearchStudio canonical section map *before* invoking
``pptx2video.build_timeline``, passes that map to the external package, then
normalizes and seals the returned timeline before Video QA can accept it.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from section_mapping_contract import (
    SectionMappingError,
    apply_mapping_to_timeline,
    canonical_section_records,
    derive_section_mapping,
    json_digest,
    normalize_existing_mapping,
    normalized_mapping_key_ids,
    read_json,
    script_slide_records,
    utc_now,
    validate_final_script_mapping,
    write_json_atomic,
)


def external_timeline_command(
    args: argparse.Namespace,
    *,
    map_path: Path,
    timeline_path: Path,
) -> list[str]:
    command = [
        args.python,
        "-m",
        args.external_module,
        "--script-json",
        str(args.script_json.resolve()),
        "--duration-report",
        str(args.duration_report.resolve()),
        "--section-map",
        str(map_path),
        "--out",
        str(timeline_path),
    ]
    optional = (
        ("--visual-cue-plan", args.visual_cue_plan),
        ("--visual-cues", args.visual_cues),
        ("--captions-vtt", args.captions_vtt),
        ("--audio-dir", args.audio_dir),
        ("--video", args.video),
    )
    for flag, path in optional:
        if path is not None:
            command.extend([flag, str(path.resolve())])
    return command


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--canonical-sections", required=True, type=Path)
    parser.add_argument("--script-json", required=True, type=Path)
    parser.add_argument("--duration-report", type=Path)
    parser.add_argument("--visual-cue-plan", type=Path)
    parser.add_argument("--visual-cues", type=Path)
    parser.add_argument("--captions-vtt", type=Path)
    parser.add_argument("--audio-dir", type=Path)
    parser.add_argument("--video", type=Path)
    parser.add_argument("--map-out", required=True, type=Path)
    parser.add_argument("--mapping-report-out", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate the final Reel slide identities without writing or invoking pptx2video.",
    )
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument(
        "--external-module",
        default="pptx2video.build_timeline",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--external-timeout-seconds",
        type=float,
        default=120.0,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    if args.external_timeout_seconds <= 0:
        parser.error("--external-timeout-seconds must be positive")
    if not args.validate_only:
        missing = [
            flag
            for flag, value in (
                ("--duration-report", args.duration_report),
                ("--mapping-report-out", args.mapping_report_out),
                ("--out", args.out),
            )
            if value is None
        ]
        if missing:
            parser.error("required unless --validate-only: " + ", ".join(missing))
    return args


def main() -> int:
    args = parse_args()
    canonical = canonical_section_records(read_json(args.canonical_sections.resolve()))
    canonical_ids = [section["id"] for section in canonical]
    canonical_set = set(canonical_ids)
    slides = script_slide_records(read_json(args.script_json.resolve()))
    map_out = args.map_out.resolve()
    raw_mapping = read_json(map_out) if map_out.is_file() else None
    raw_mapping_ids = normalized_mapping_key_ids(raw_mapping, canonical_set)
    existing = normalize_existing_mapping(
        raw_mapping,
        slides,
        allowed_section_ids=canonical_set,
    )
    mapping, report = derive_section_mapping(
        canonical,
        slides,
        existing_mapping=existing,
        ignored_extra_section_ids=sorted(set(raw_mapping_ids) - canonical_set),
    )
    validate_final_script_mapping(canonical, slides, mapping)
    if args.validate_only:
        print(
            f"[build_reel_timeline] validated {len(canonical)} canonical mappings "
            f"across {len(slides)} final slides"
        )
        return 0

    # Missing identities and non-contiguous mappings fail above, before the
    # external process or any accepted bundle file is replaced.
    final_timeline = args.out.resolve()
    final_timeline.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="paper2video-timeline-",
        dir=final_timeline.parent,
    ) as temporary:
        external_map = Path(temporary) / "section_slide_map.json"
        external_out = Path(temporary) / "timeline.json"
        write_json_atomic(external_map, mapping)
        command = external_timeline_command(
            args,
            map_path=external_map,
            timeline_path=external_out,
        )
        try:
            completed = subprocess.run(
                command,
                check=False,
                timeout=args.external_timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise SectionMappingError(
                "external pptx2video timeline builder timed out after "
                f"{args.external_timeout_seconds:g}s; the previous final timeline "
                "was left untouched"
            ) from exc
        if completed.returncode != 0:
            raise SectionMappingError(
                "external pptx2video timeline builder failed with exit code "
                f"{completed.returncode}; the previous final timeline was left untouched"
            )
        current_mapping = normalize_existing_mapping(
            read_json(external_map),
            slides,
            allowed_section_ids=canonical_set,
        )
        if json_digest(current_mapping) != report["input_digests"]["mapping_sha256"]:
            raise SectionMappingError(
                "the section map changed while the external timeline builder was running; "
                "the previous final timeline was left untouched"
            )
        normalized = apply_mapping_to_timeline(
            read_json(external_out),
            mapping,
            canonical_ids,
            mapping_report=report,
        )
        resources = normalized.get("resources")
        if isinstance(resources, dict):
            resources["section_map"] = str(map_out)

    report["timeline_sha256"] = json_digest(normalized)
    report["sealed_at"] = utc_now()
    report["external_timeline_module"] = args.external_module
    write_json_atomic(map_out, mapping)
    write_json_atomic(final_timeline, normalized)
    write_json_atomic(args.mapping_report_out.resolve(), report)
    print(
        f"[build_reel_timeline] wrote {final_timeline} with "
        f"{len(canonical)} canonical mappings"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SectionMappingError as exc:
        raise SystemExit(f"[build_reel_timeline] {exc}") from exc
