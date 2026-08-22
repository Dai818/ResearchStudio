#!/usr/bin/env python3
"""Prepare Route A's downloadable PPTX with the pptx2video edit protocol.

Animated decks use pptx2video's official bootstrap. Static decks keep their
visual behavior and bind each slide narration to one existing top-level shape,
then use the package's public protocol writer. The raw PPT-Master export is
never modified or published.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


REPORT_SCHEMA = "paper2video_editable_pptx_publication.v1"
PROTOCOL_SCHEMA = "paper2video_editable_pptx.v2"
NO_ENTRANCE_EFFECT = "has no native entrance effects to bootstrap"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_sections(path: Path) -> list[dict[str, str]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"could not read narration script {path}: {exc}") from exc
    raw_sections = payload.get("sections") if isinstance(payload, dict) else None
    if not isinstance(raw_sections, list) or not raw_sections:
        raise RuntimeError("narration script has no sections")
    sections: list[dict[str, str]] = []
    seen: set[str] = set()
    for position, raw in enumerate(raw_sections, start=1):
        if not isinstance(raw, dict):
            raise RuntimeError(f"narration section {position} must be an object")
        section_id = str(raw.get("id") or "").strip()
        text = str(raw.get("text") or "").strip()
        heading = str(raw.get("heading") or section_id).strip()
        if not section_id or section_id in seen:
            raise RuntimeError(
                f"narration section {position} has a missing or duplicate id"
            )
        if not text:
            raise RuntimeError(f"narration section {section_id!r} has no text")
        seen.add(section_id)
        sections.append({"id": section_id, "heading": heading, "text": text})
    return sections


def shape_description(shape: Any) -> str:
    element = getattr(shape, "_element", None)
    if element is None:
        return ""
    for node in element.iter():
        if str(getattr(node, "tag", "")).rsplit("}", 1)[-1] == "cNvPr":
            return str(node.get("descr") or "")
    return ""


def visible_texts(shape: Any) -> list[str]:
    values: list[str] = []
    if getattr(shape, "has_text_frame", False):
        text = " ".join(str(getattr(shape, "text", "") or "").split())
        if text:
            values.append(text)
    children = getattr(shape, "shapes", None)
    if children is not None:
        for child in children:
            values.extend(visible_texts(child))
    return values


def shape_records(
    slide: Any,
    *,
    slide_width: int,
    slide_height: int,
) -> list[dict[str, object]]:
    return [
        {
            "shape_id": str(shape.shape_id),
            "shape_name": str(shape.name or ""),
            "description": shape_description(shape),
            "visible_texts": visible_texts(shape),
            "bbox": [
                float(shape.left) / slide_width,
                float(shape.top) / slide_height,
                float(shape.width) / slide_width,
                float(shape.height) / slide_height,
            ],
        }
        for shape in slide.shapes
    ]


def choose_narration_shape(shapes: list[dict[str, object]]) -> dict[str, object]:
    if not shapes:
        raise RuntimeError("a static slide has no top-level narration target")

    def score(shape: dict[str, object]) -> tuple[object, ...]:
        name = str(shape.get("shape_name") or "").strip().lower()
        description = str(shape.get("description") or "")
        bbox = shape.get("bbox") or [0.0, 0.0, 0.0, 0.0]
        try:
            area = float(bbox[2]) * float(bbox[3])  # type: ignore[index]
            top = float(bbox[1])  # type: ignore[index]
        except (IndexError, TypeError, ValueError):
            area, top = 0.0, 1.0
        chrome = any(
            token in name
            for token in ("background", "footer", "masthead", "page-number")
        ) or top >= 0.9
        cue_anchor = name.startswith("cue_") or "cue_" in description
        return (
            not chrome,
            bool(shape.get("visible_texts")),
            not cue_anchor,
            area,
            -int(str(shape.get("shape_id") or "0")),
        )

    return max(shapes, key=score)


def seed_static_protocol(
    source_pptx: Path,
    sections: list[dict[str, str]],
    output_pptx: Path,
) -> dict[str, Any]:
    from pptx import Presentation
    from pptx2video.editable_pptx import (
        canonicalize_user_script,
        parse_marked_transcript,
        write_protocol_to_pptx,
    )

    presentation = Presentation(str(source_pptx))
    if len(presentation.slides) != len(sections):
        raise RuntimeError(
            f"script section count {len(sections)} != "
            f"PPTX slide count {len(presentation.slides)}"
        )
    slide_width = int(presentation.slide_width)
    slide_height = int(presentation.slide_height)
    protocol_slides: list[dict[str, Any]] = []
    targets: list[dict[str, str]] = []
    for index, (slide, section) in enumerate(
        zip(presentation.slides, sections),
        start=1,
    ):
        target = choose_narration_shape(
            shape_records(
                slide,
                slide_width=slide_width,
                slide_height=slide_height,
            )
        )
        raw_script = canonicalize_user_script(section["text"])
        transcript, markers = parse_marked_transcript(raw_script)
        if not transcript:
            raise RuntimeError(
                f"narration section {section['id']!r} became empty after normalization"
            )
        suffix = re.sub(r"[^A-Za-z0-9_.:-]+", "-", section["id"]).strip("-")
        handle = f"narration-{index:02d}-{suffix or 'slide'}"
        semantic = section["heading"] or section["id"]
        block = {
            "handle": handle,
            "shape_id": str(target["shape_id"]),
            "shape_name": str(target.get("shape_name") or handle),
            "semantic": semantic,
            "semantic_concise": semantic,
            "semantic_detailed": transcript,
            "visible_texts": list(target.get("visible_texts") or []),
            "bbox": target.get("bbox"),
            "raw_transcript": raw_script,
            "transcript": transcript,
            "markers": markers,
            "effects": [],
            "script_source": "user_script",
            "order_source": "author_notes",
            "handle_resolution": "alt_text_handle",
        }
        protocol_slides.append(
            {
                "index": index,
                "section_id": section["id"],
                "transcript": transcript,
                "blocks": [block],
            }
        )
        targets.append(
            {
                "section_id": section["id"],
                "shape_id": str(target["shape_id"]),
                "handle": handle,
            }
        )
    write_report = write_protocol_to_pptx(
        source_pptx,
        {
            "schema_version": PROTOCOL_SCHEMA,
            "slide_count": len(protocol_slides),
            "slide_size_emu": [slide_width, slide_height],
            "effect_count": 0,
            "native_effect_count": 0,
            "slides": protocol_slides,
        },
        output_pptx,
    )
    return {"targets": targets, "writeback": write_report}


def normalized_transcript(text: str) -> str:
    from pptx2video.editable_pptx import (
        canonicalize_user_script,
        parse_marked_transcript,
    )

    transcript, _ = parse_marked_transcript(canonicalize_user_script(text))
    return transcript


def validate_protocol(
    protocol: dict[str, Any],
    sections: list[dict[str, str]],
    pptx_path: Path,
) -> dict[str, Any]:
    if protocol.get("schema_version") != PROTOCOL_SCHEMA:
        raise RuntimeError("pptx2video returned an unsupported protocol version")
    slides = protocol.get("slides")
    if not isinstance(slides, list) or len(slides) != len(sections):
        raise RuntimeError("editable protocol slide count does not match script.json")
    narrated_blocks = 0
    canonical_alt_blocks = 0
    for index, (slide, section) in enumerate(zip(slides, sections), start=1):
        if not isinstance(slide, dict):
            raise RuntimeError(f"slide {index} has no editable protocol record")
        if str(slide.get("section_id") or "") != section["id"]:
            raise RuntimeError(f"slide {index} has the wrong section id")
        if str(slide.get("transcript") or "") != normalized_transcript(section["text"]):
            raise RuntimeError(f"slide {index} narration differs from script.json")
        if not slide.get("notes_part"):
            raise RuntimeError(f"slide {index} has no canonical Author Notes part")
        blocks = slide.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            raise RuntimeError(f"slide {index} has no editable protocol blocks")
        slide_narrated = 0
        slide_canonical_narrated = 0
        for block in blocks:
            if not isinstance(block, dict):
                continue
            narrated = bool(str(block.get("transcript") or ""))
            canonical_alt = (
                str(block.get("alt_text_handle") or "")
                == str(block.get("handle") or "")
            )
            if narrated:
                slide_narrated += 1
            if canonical_alt:
                canonical_alt_blocks += 1
            if narrated and canonical_alt:
                slide_canonical_narrated += 1
        if not slide_narrated:
            raise RuntimeError(f"slide {index} has no narrated protocol block")
        if not slide_canonical_narrated:
            raise RuntimeError(
                f"slide {index} narration has no canonical Alt Text handle"
            )
        narrated_blocks += slide_narrated
    if protocol.get("source_sha256") != sha256_file(pptx_path):
        raise RuntimeError("protocol evidence does not hash the output PPTX")
    if canonical_alt_blocks < len(sections):
        raise RuntimeError("canonical Alt Text is incomplete")
    return {
        "slide_count": len(slides),
        "narrated_block_count": narrated_blocks,
        "canonical_alt_block_count": canonical_alt_blocks,
        "effect_count": int(protocol.get("effect_count") or 0),
        "native_effect_count": int(protocol.get("native_effect_count") or 0),
        "script_sources": list(protocol.get("script_sources") or []),
    }


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    with tempfile.NamedTemporaryFile(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=path.parent,
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
        temporary.write(data)
    try:
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def prepare(
    source_pptx: Path,
    script_json: Path,
    output_pptx: Path,
    report_path: Path,
) -> dict[str, Any]:
    from pptx2video.editable_pptx import (
        ProtocolError,
        bootstrap_protocol,
        extract_protocol,
        write_protocol_to_pptx,
    )

    source_pptx = source_pptx.expanduser().resolve()
    script_json = script_json.expanduser().resolve()
    output_pptx = output_pptx.expanduser().resolve()
    report_path = report_path.expanduser().resolve()
    named_paths = {
        "source PPTX": source_pptx,
        "script JSON": script_json,
        "output PPTX": output_pptx,
        "report JSON": report_path,
    }
    aliases: dict[Path, list[str]] = {}
    for label, path in named_paths.items():
        aliases.setdefault(path, []).append(label)
    collisions = [labels for labels in aliases.values() if len(labels) > 1]
    if collisions:
        raise RuntimeError(
            "protocol publication paths must be distinct: "
            + "; ".join(" = ".join(labels) for labels in collisions)
        )
    if not source_pptx.is_file() or source_pptx.stat().st_size <= 0:
        raise RuntimeError(f"source PPTX is missing or empty: {source_pptx}")
    sections = load_sections(script_json)
    output_pptx.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=output_pptx.stem + ".protocol.",
        suffix=".pptx",
        dir=output_pptx.parent,
        delete=False,
    ) as temporary:
        candidate = Path(temporary.name)
    with tempfile.NamedTemporaryFile(
        prefix=output_pptx.stem + ".canonical.",
        suffix=".pptx",
        dir=output_pptx.parent,
        delete=False,
    ) as canonical_temporary:
        canonical_candidate = Path(canonical_temporary.name)
    candidate.unlink(missing_ok=True)
    canonical_candidate.unlink(missing_ok=True)
    strategy = "pptx2video_bootstrap"
    bootstrap_report: dict[str, Any] | None = None
    static_seed: dict[str, Any] | None = None
    try:
        try:
            bootstrap_report = bootstrap_protocol(source_pptx, script_json, candidate)
        except ProtocolError as exc:
            if NO_ENTRANCE_EFFECT not in str(exc):
                raise
            strategy = "static_protocol_bridge"
            candidate.unlink(missing_ok=True)
            static_seed = seed_static_protocol(source_pptx, sections, candidate)
        protocol = extract_protocol(candidate, ids_from_script=script_json)
        writeback = write_protocol_to_pptx(
            candidate,
            protocol,
            canonical_candidate,
        )
        protocol = extract_protocol(
            canonical_candidate,
            ids_from_script=script_json,
        )
        evidence = validate_protocol(protocol, sections, canonical_candidate)
        os.replace(canonical_candidate, output_pptx)
        output_hash = sha256_file(output_pptx)
        if protocol.get("source_sha256") != output_hash:
            raise RuntimeError("output PPTX changed during atomic publication")
        protocol = dict(protocol)
        protocol["source_pptx"] = str(output_pptx)
        report = {
            "schema_version": REPORT_SCHEMA,
            "passed": True,
            "strategy": strategy,
            "pptx2video_version": importlib.metadata.version("pptx2video"),
            "source_pptx": str(source_pptx),
            "source_sha256": sha256_file(source_pptx),
            "script_json": str(script_json),
            "script_sha256": sha256_file(script_json),
            "output_pptx": str(output_pptx),
            "output_sha256": output_hash,
            "protocol_schema_version": protocol["schema_version"],
            "validation": evidence,
            "bootstrap": bootstrap_report,
            "static_seed": static_seed,
            "canonical_writeback": writeback,
            "protocol": protocol,
        }
        write_json_atomic(report_path, report)
        return report
    finally:
        candidate.unlink(missing_ok=True)
        canonical_candidate.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pptx", type=Path, help="Raw/working PPTX source")
    parser.add_argument("--script-json", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = prepare(args.pptx, args.script_json, args.output, args.report)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"[prepare_editable_pptx] {exc}") from exc
    print(
        "[prepare_editable_pptx] "
        f"{report['strategy']} validated {report['validation']['slide_count']} slides "
        f"-> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
