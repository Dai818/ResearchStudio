#!/usr/bin/env python3
"""Build and enforce the canonical Paper2Video -> Paper2Reel section map.

The generic pptx2video renderer owns pixels, audio, captions, and the base
timeline.  This module owns the ResearchStudio-specific identity bridge from
paper2assets canonical section ids to video slides.  It never renders media.

The raw ``section_slide_map.json`` remains a plain ``{section: [slides]}``
object so it can be passed to pptx2video 0.5.x.  A companion report records how
each mapping was obtained. Only explicit mappings and per-slide
``canonical_section_ids`` are accepted; the contract never publishes a
semantic, filename, heading, or slide-order guess.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPORT_SCHEMA = "paper2video_section_mapping.v1"
VIDEO_QA_SCHEMA = "paper2video_qa.v1"
QA_ACCEPTANCE_SCHEMA = "paper2video_reel_qa_acceptance.v3"
QA_INPUTS_SCHEMA = "paper2video_qa_inputs.v1"
NON_BLOCKING_WARNING_CODES = frozenset({"audio_extra_files"})
AUTHORITY_RELEASE_ENV = "RESEARCHSTUDIO_REEL_AUTHORITY_RELEASE_ID"
AUTHORITY_RELEASE_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}\Z")


class SectionMappingError(ValueError):
    """A mapping input is malformed or cannot be reconciled safely."""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise SectionMappingError(f"{label} is missing")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise SectionMappingError(f"{label} is not a valid ISO timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise SectionMappingError(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SectionMappingError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SectionMappingError(f"invalid JSON {path}: {exc}") from exc


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        temporary = Path(handle.name)
    temporary.replace(path)


def json_digest(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise SectionMappingError(f"cannot hash QA input {path}: {exc}") from exc
    return digest.hexdigest()


def _bundle_relative(path: Path, bundle_dir: Path, label: str) -> str:
    try:
        return path.resolve().relative_to(bundle_dir.resolve()).as_posix()
    except ValueError as exc:
        raise SectionMappingError(f"{label} escapes the Reel bundle: {path}") from exc


def build_qa_input_manifest(
    bundle_dir: Path,
    qa_report: dict[str, Any],
) -> tuple[dict[str, Any], list[Path]]:
    """Hash every file inspected by Video QA and reject unsafe input paths."""
    inputs = qa_report.get("inputs")
    if not isinstance(inputs, dict):
        raise SectionMappingError("Video QA report has no inputs object")
    artifacts: list[dict[str, Any]] = []
    freshness_paths: list[Path] = []
    for name, raw_path in sorted(inputs.items()):
        if raw_path is None or raw_path == "":
            continue
        if not isinstance(raw_path, str):
            raise SectionMappingError(f"Video QA input {name!r} is not a path string")
        candidate = Path(raw_path).expanduser()
        path = (candidate if candidate.is_absolute() else bundle_dir / candidate).resolve()
        relative = _bundle_relative(path, bundle_dir, f"Video QA input {name!r}")
        if not path.exists():
            raise SectionMappingError(f"Video QA input {name!r} is missing: {path}")
        freshness_paths.append(path)
        if path.is_file():
            artifacts.append(
                {
                    "name": name,
                    "path": relative,
                    "kind": "file",
                    "size": path.stat().st_size,
                    "sha256": file_digest(path),
                }
            )
            continue
        if not path.is_dir():
            raise SectionMappingError(f"Video QA input {name!r} is not a file or directory: {path}")
        files: list[dict[str, Any]] = []
        try:
            descendants = sorted(item for item in path.rglob("*") if item.is_file())
        except OSError as exc:
            raise SectionMappingError(f"cannot enumerate Video QA input {name!r}: {exc}") from exc
        for item in descendants:
            resolved = item.resolve()
            _bundle_relative(resolved, bundle_dir, f"Video QA input {name!r} file")
            freshness_paths.append(resolved)
            files.append(
                {
                    "path": item.relative_to(path).as_posix(),
                    "size": resolved.stat().st_size,
                    "sha256": file_digest(resolved),
                }
            )
        artifacts.append(
            {
                "name": name,
                "path": relative,
                "kind": "directory",
                "sha256": json_digest(files),
                "files": files,
            }
        )
    if not artifacts:
        raise SectionMappingError("Video QA report identifies no inspected input artifacts")
    return {"schema_version": QA_INPUTS_SCHEMA, "artifacts": artifacts}, freshness_paths


def indices_are_contiguous(indices: list[int]) -> bool:
    return bool(indices) and indices == list(range(indices[0], indices[-1] + 1))


def normalize_id(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")


def canonical_section_records(payload: Any) -> list[dict[str, Any]]:
    sections = payload.get("sections") if isinstance(payload, dict) else None
    if not isinstance(sections, list) or not sections:
        raise SectionMappingError("canonical sections JSON must contain a non-empty sections array")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for position, raw in enumerate(sections, start=1):
        if not isinstance(raw, dict):
            raise SectionMappingError(f"canonical section {position} is not an object")
        section_id = normalize_id(raw.get("id"))
        if not section_id:
            raise SectionMappingError(f"canonical section {position} has no valid id")
        if section_id in seen:
            raise SectionMappingError(f"duplicate canonical section id: {section_id}")
        seen.add(section_id)
        record = dict(raw)
        record["id"] = section_id
        out.append(record)
    return out


def _declared_ids(raw: dict[str, Any]) -> list[str]:
    value = raw.get("canonical_section_ids")
    if value is None:
        single = raw.get("canonical_section_id")
        value = [] if single is None else [single]
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list):
        raise SectionMappingError("canonical_section_ids must be a string or an array")
    out: list[str] = []
    for item in value:
        section_id = normalize_id(item)
        if section_id and section_id not in out:
            out.append(section_id)
    return out


def script_slide_records(payload: Any) -> list[dict[str, Any]]:
    sections = payload.get("sections") if isinstance(payload, dict) else None
    if not isinstance(sections, list) or not sections:
        raise SectionMappingError("script JSON must contain a non-empty sections array")
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(sections, start=1):
        if not isinstance(raw, dict):
            raise SectionMappingError(f"script section {index} is not an object")
        out.append(
            {
                "index": index,
                "id": str(raw.get("id") or f"slide-{index:02d}"),
                "heading": str(raw.get("heading") or raw.get("title") or ""),
                "text": str(raw.get("text") or raw.get("script") or ""),
                "canonical_section_ids": _declared_ids(raw),
            }
        )
    return out


def _slide_lookup(slides: list[dict[str, Any]]) -> dict[str, set[int]]:
    lookup: dict[str, set[int]] = {}
    for slide in slides:
        index = int(slide["index"])
        for key in (
            str(index),
            f"{index:02d}",
            f"slide-{index}",
            str(slide.get("id") or ""),
            str(slide.get("heading") or ""),
        ):
            normalized = normalize_id(key)
            if normalized:
                lookup.setdefault(normalized, set()).add(index)
    return lookup


def normalized_mapping_key_ids(
    payload: Any,
    allowed_section_ids: set[str] | None = None,
) -> list[str]:
    if payload is None:
        return []
    if not isinstance(payload, dict):
        raise SectionMappingError("section slide map must be a JSON object")
    out: list[str] = []
    seen_relevant: set[str] = set()
    for key in payload:
        section_id = normalize_id(key)
        if not section_id:
            if allowed_section_ids is None:
                raise SectionMappingError(f"invalid section id in map: {key!r}")
            continue
        relevant = allowed_section_ids is None or section_id in allowed_section_ids
        if relevant and section_id in seen_relevant:
            raise SectionMappingError(
                f"section map keys collide after normalization: {key!r} -> {section_id!r}"
            )
        if relevant:
            seen_relevant.add(section_id)
        out.append(section_id)
    return out


def normalize_existing_mapping(
    payload: Any,
    slides: list[dict[str, Any]],
    *,
    allowed_section_ids: set[str] | None = None,
) -> dict[str, list[int]]:
    normalized_mapping_key_ids(payload, allowed_section_ids)
    lookup = _slide_lookup(slides)
    out: dict[str, list[int]] = {}

    def resolve(value: object) -> int:
        if isinstance(value, bool):
            raise SectionMappingError(f"section map has invalid boolean slide reference: {value!r}")
        if isinstance(value, int):
            index = value
        elif isinstance(value, str) and value.strip().isdigit():
            index = int(value.strip())
        else:
            key = normalize_id(value)
            if key not in lookup:
                raise SectionMappingError(f"section map references unknown slide: {value!r}")
            matches = lookup[key]
            if len(matches) != 1:
                raise SectionMappingError(
                    f"section map slide reference is ambiguous: {value!r} -> {sorted(matches)}"
                )
            index = next(iter(matches))
        if index < 1 or index > len(slides):
            raise SectionMappingError(f"section map slide index is out of range: {index}")
        return index

    normalized_items = [
        (key, value, normalize_id(key)) for key, value in (payload or {}).items()
    ]
    for key, value, section_id in normalized_items:
        if allowed_section_ids is not None and section_id not in allowed_section_ids:
            continue
        if not isinstance(value, list):
            raise SectionMappingError(
                f"legacy/scalar section map entry {key!r} is not accepted. "
                "Migrate the complete file to grouped form such as "
                '{"method": ["P05", "P06"]}; do not mix scalar and list shapes.'
            )
        indices = sorted({resolve(item) for item in value})
        if not indices:
            raise SectionMappingError(f"section map entry is empty: {section_id}")
        out[section_id] = indices
    normalized = {key: sorted(set(value)) for key, value in out.items()}
    for section_id, indices in normalized.items():
        if not indices_are_contiguous(indices):
            raise SectionMappingError(
                f"section map entry {section_id} must use one continuous slide range; "
                f"got {indices}. Add the intervening slides or declare a single best slide."
            )
    return normalized


def derive_section_mapping(
    canonical_sections: list[dict[str, Any]],
    slides: list[dict[str, Any]],
    *,
    existing_mapping: dict[str, list[int]] | None = None,
    ignored_extra_section_ids: list[str] | None = None,
) -> tuple[dict[str, list[int]], dict[str, Any]]:
    if not slides:
        raise SectionMappingError("cannot map canonical sections without video slides")
    canonical_ids = [section["id"] for section in canonical_sections]
    canonical_set = set(canonical_ids)
    for slide in slides:
        unknown = [sid for sid in slide.get("canonical_section_ids", []) if sid not in canonical_set]
        if unknown:
            raise SectionMappingError(
                f"slide {slide['index']} declares unknown canonical section ids: {', '.join(unknown)}"
            )

    supplied = existing_mapping or {}
    ignored_extra_ids = sorted(
        (set(supplied) - canonical_set) | set(ignored_extra_section_ids or [])
    )
    mapping = {
        key: list(value)
        for key, value in supplied.items()
        if key in canonical_set
    }
    details: dict[str, dict[str, Any]] = {}

    # Only the explicit map or the final script schema field is publishable.
    for section in canonical_sections:
        section_id = section["id"]
        declared = sorted({
            int(slide["index"])
            for slide in slides
            if section_id in slide.get("canonical_section_ids", [])
        })
        if mapping.get(section_id):
            if declared and mapping[section_id] != declared:
                raise SectionMappingError(
                    f"section {section_id} conflicts between authoritative "
                    f"script canonical_section_ids {declared} and explicit map "
                    f"{mapping[section_id]}; repair the final slide plan before rendering"
                )
            details[section_id] = {
                "method": "existing_map",
                "slide_indices": mapping[section_id],
            }
            continue

        if declared:
            mapping[section_id] = declared
            details[section_id] = {
                "method": "declared_canonical_ids",
                "slide_indices": mapping[section_id],
            }
            continue

    for section_id, indices in mapping.items():
        if not indices_are_contiguous(indices):
            raise SectionMappingError(
                f"section {section_id} maps to non-contiguous slides {indices}; "
                "section clips require one continuous range"
            )

    unresolved = [section["id"] for section in canonical_sections if section["id"] not in details]
    if unresolved:
        raise SectionMappingError(
            "canonical sections have no explicit slide identity: "
            + ", ".join(unresolved)
            + ". Targeted repair: add canonical_section_ids to the matching "
            "script slide(s), or add one continuous explicit range to "
            "section_slide_map.json; then rebuild only timeline metadata."
        )

    mapping = {key: sorted(set(value)) for key, value in mapping.items()}
    canonical_mapping = {section_id: mapping[section_id] for section_id in canonical_ids}
    report = {
        "schema_version": REPORT_SCHEMA,
        "created_at": utc_now(),
        "canonical_section_ids": canonical_ids,
        "slide_count": len(slides),
        "mapping": canonical_mapping,
        "input_digests": {
            "canonical_sections_sha256": json_digest(canonical_sections),
            "script_slides_sha256": json_digest(slides),
            "mapping_sha256": json_digest(canonical_mapping),
        },
        "sections": [
            {"id": section_id, **details[section_id]}
            for section_id in canonical_ids
        ],
        "ignored_extra_section_ids": ignored_extra_ids,
    }
    return canonical_mapping, report


def validate_final_script_mapping(
    canonical_sections: list[dict[str, Any]],
    slides: list[dict[str, Any]],
    mapping: dict[str, list[int]],
) -> None:
    """Require the final creative script to carry the exact explicit map."""
    for section in canonical_sections:
        section_id = section["id"]
        declared = sorted({
            int(slide["index"])
            for slide in slides
            if section_id in slide.get("canonical_section_ids", [])
        })
        if declared != mapping.get(section_id):
            raise SectionMappingError(
                f"final script canonical_section_ids for {section_id} are "
                f"{declared or 'missing'}, expected {mapping.get(section_id)}. "
                "Regenerate the final P01-style script from the explicit slide plan "
                "before PPTX, TTS, or video rendering."
            )


def invalid_timeline_sections(
    timeline: Any,
    required_ids: list[str],
) -> dict[str, str]:
    if not isinstance(timeline, dict):
        return {section_id: "timeline is not an object" for section_id in required_ids}
    valid_indices: set[int] = set()
    duplicate_indices: set[int] = set()
    for slide in timeline.get("slides", []):
        if not isinstance(slide, dict):
            continue
        try:
            index = int(slide.get("index"))
        except (TypeError, ValueError):
            continue
        if index in valid_indices:
            duplicate_indices.add(index)
        valid_indices.add(index)
    sections: dict[str, dict[str, Any]] = {}
    duplicate_section_ids: set[str] = set()
    for section in timeline.get("sections", []):
        if not isinstance(section, dict):
            continue
        section_id = normalize_id(section.get("id"))
        if not section_id:
            continue
        if section_id in sections:
            duplicate_section_ids.add(section_id)
            continue
        sections[section_id] = section
    invalid: dict[str, str] = {}
    if duplicate_indices:
        invalid["__timeline_slides__"] = (
            "duplicate slide indices: " + ", ".join(map(str, sorted(duplicate_indices)))
        )
    if duplicate_section_ids:
        invalid["__timeline_sections__"] = (
            "section ids collide after normalization: "
            + ", ".join(sorted(duplicate_section_ids))
        )
    for raw_id in required_ids:
        section_id = normalize_id(raw_id)
        section = sections.get(section_id)
        if section is None:
            invalid[section_id] = "missing section id"
            continue
        raw_indices = section.get("slide_indices")
        if not isinstance(raw_indices, list) or not raw_indices:
            invalid[section_id] = "empty slide_indices"
            continue
        try:
            indices = [int(index) for index in raw_indices]
        except (TypeError, ValueError):
            invalid[section_id] = "non-integer slide index"
            continue
        if indices != sorted(set(indices)):
            invalid[section_id] = "slide indices must be unique and ascending"
            continue
        if not indices_are_contiguous(indices):
            invalid[section_id] = "slide indices must form one continuous range"
            continue
        unknown = [index for index in indices if index not in valid_indices]
        if unknown:
            invalid[section_id] = "unknown slide indices: " + ", ".join(map(str, unknown))
    return invalid


def apply_mapping_to_timeline(
    timeline: Any,
    mapping: dict[str, list[int]],
    canonical_ids: list[str],
    *,
    mapping_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(timeline, dict):
        raise SectionMappingError("timeline JSON must be an object")
    slides = timeline.get("slides")
    if not isinstance(slides, list) or not slides:
        raise SectionMappingError("timeline JSON must contain a non-empty slides array")
    slide_by_index: dict[int, dict[str, Any]] = {}
    for slide in slides:
        if not isinstance(slide, dict):
            raise SectionMappingError("timeline slide is not an object")
        try:
            index = int(slide.get("index"))
        except (TypeError, ValueError) as exc:
            raise SectionMappingError("timeline slide has an invalid index") from exc
        if index in slide_by_index:
            raise SectionMappingError(f"timeline contains duplicate slide index: {index}")
        segment = slide.get("segment")
        if not isinstance(segment, dict) or segment.get("start") is None or segment.get("end") is None:
            raise SectionMappingError(f"timeline slide {index} has no segment start/end")
        slide_by_index[index] = slide

    canonical_set = set(canonical_ids)
    reverse: dict[int, list[str]] = {index: [] for index in slide_by_index}
    aliases: dict[str, dict[str, Any]] = {}
    flat_chunks = [chunk for chunk in timeline.get("chunks", []) if isinstance(chunk, dict)]
    for section_id in canonical_ids:
        indices = mapping.get(section_id) or []
        unknown = [index for index in indices if index not in slide_by_index]
        if not indices or unknown:
            reason = "no slides" if not indices else f"unknown slides {unknown}"
            raise SectionMappingError(f"canonical section {section_id} has {reason}")
        if not indices_are_contiguous(indices):
            raise SectionMappingError(
                f"canonical section {section_id} must use one continuous slide range; got {indices}"
            )
        selected = [slide_by_index[index] for index in indices]
        for index in indices:
            reverse[index].append(section_id)
        chunk_ids: list[str] = []
        for slide in selected:
            slide_chunks = slide.get("chunks")
            if isinstance(slide_chunks, list):
                chunk_ids.extend(
                    str(chunk.get("id"))
                    for chunk in slide_chunks
                    if isinstance(chunk, dict) and chunk.get("id")
                )
            else:
                chunk_ids.extend(
                    str(chunk.get("id"))
                    for chunk in flat_chunks
                    if chunk.get("id") and int(chunk.get("slide_index") or -1) == int(slide["index"])
                )
        start = min(float(slide["segment"]["start"]) for slide in selected)
        end = max(float(slide["segment"]["end"]) for slide in selected)
        aliases[section_id] = {
            "id": section_id,
            "slide_indices": list(indices),
            "slide_ids": [str(slide.get("id") or f"slide-{slide['index']}") for slide in selected],
            "chunk_ids": chunk_ids,
            "start": round(start, 3),
            "end": round(end, 3),
            "seconds": round(end - start, 3),
        }

    for index, slide in slide_by_index.items():
        slide["canonical_section_ids"] = reverse[index]

    original_sections = timeline.get("sections") if isinstance(timeline.get("sections"), list) else []
    preserved = [
        section
        for section in original_sections
        if not isinstance(section, dict) or normalize_id(section.get("id")) not in canonical_set
    ]
    timeline["sections"] = preserved + [aliases[section_id] for section_id in canonical_ids]
    report_digests = (
        mapping_report.get("input_digests", {})
        if isinstance(mapping_report, dict)
        else {}
    )
    timeline["section_mapping"] = {
        "schema_version": REPORT_SCHEMA,
        "canonical_section_ids": canonical_ids,
        "canonical_sections_sha256": report_digests.get("canonical_sections_sha256"),
        "script_slides_sha256": report_digests.get("script_slides_sha256"),
        "mapping_sha256": report_digests.get("mapping_sha256") or json_digest(mapping),
    }
    invalid = invalid_timeline_sections(timeline, canonical_ids)
    if invalid:
        detail = "; ".join(f"{key} ({value})" for key, value in invalid.items())
        raise SectionMappingError(f"normalized timeline mapping is invalid: {detail}")
    return timeline


def validate_bundle_mapping_receipt(bundle_dir: Path) -> dict[str, Any]:
    """Verify a Video-stage mapping receipt without mutating accepted output."""
    bundle_dir = bundle_dir.resolve()
    meta_dir = bundle_dir / "assets" / "meta"
    sections_path = meta_dir / "sections.json"
    script_path = bundle_dir / "assets" / "audio" / "script.json"
    timeline_path = meta_dir / "timeline.json"
    map_path = meta_dir / "section_slide_map.json"
    report_path = meta_dir / "section_mapping_report.json"

    canonical = canonical_section_records(read_json(sections_path))
    canonical_ids = [section["id"] for section in canonical]
    slides = script_slide_records(read_json(script_path))
    mapping = normalize_existing_mapping(
        read_json(map_path),
        slides,
        allowed_section_ids=set(canonical_ids),
    )
    validate_final_script_mapping(canonical, slides, mapping)
    report = read_json(report_path)
    timeline = read_json(timeline_path)
    if not isinstance(report, dict) or report.get("schema_version") != REPORT_SCHEMA:
        raise SectionMappingError(
            "section_mapping_report.json is missing the current receipt schema; "
            "rebuild timeline metadata in Paper2Video before Video QA"
        )
    parse_utc_timestamp(report.get("sealed_at"), "section mapping receipt sealed_at")
    expected_digests = {
        "canonical_sections_sha256": json_digest(canonical),
        "script_slides_sha256": json_digest(slides),
        "mapping_sha256": json_digest(mapping),
    }
    actual_digests = report.get("input_digests")
    if not isinstance(actual_digests, dict):
        raise SectionMappingError("section mapping receipt has no input_digests")
    stale = [
        name
        for name, digest in expected_digests.items()
        if actual_digests.get(name) != digest
    ]
    if stale:
        raise SectionMappingError(
            "section mapping receipt is stale for "
            + ", ".join(stale)
            + "; rebuild the map/timeline and rerun Video QA"
        )
    expected_canonical_map = {section_id: mapping.get(section_id) for section_id in canonical_ids}
    if report.get("mapping") != expected_canonical_map:
        raise SectionMappingError("section mapping report does not match section_slide_map.json")

    timeline_receipt = timeline.get("section_mapping") if isinstance(timeline, dict) else None
    if not isinstance(timeline_receipt, dict):
        raise SectionMappingError("timeline has no canonical section_mapping receipt")
    for name, digest in expected_digests.items():
        if timeline_receipt.get(name) != digest:
            raise SectionMappingError(
                f"timeline section mapping receipt is stale for {name}; "
                "rebuild timeline metadata and rerun Video QA"
            )
    sealed_timeline = report.get("timeline_sha256")
    if not isinstance(sealed_timeline, str) or sealed_timeline != json_digest(timeline):
        raise SectionMappingError(
            "timeline changed after the section mapping receipt was sealed; "
            "rerun Video QA after rebuilding timeline metadata"
        )

    invalid = invalid_timeline_sections(timeline, canonical_ids)
    if invalid:
        detail = "; ".join(f"{key} ({value})" for key, value in invalid.items())
        raise SectionMappingError(f"timeline canonical mappings are invalid: {detail}")
    timeline_sections = {
        normalize_id(section.get("id")): section
        for section in timeline.get("sections", [])
        if isinstance(section, dict) and normalize_id(section.get("id"))
    }
    for section_id in canonical_ids:
        actual = [int(index) for index in timeline_sections[section_id]["slide_indices"]]
        if actual != mapping[section_id]:
            raise SectionMappingError(
                f"timeline section {section_id} disagrees with section_slide_map.json"
            )
    reverse = {index: [] for index in range(1, len(slides) + 1)}
    for section_id in canonical_ids:
        for index in mapping[section_id]:
            reverse[index].append(section_id)
    timeline_slides = {
        int(slide["index"]): slide
        for slide in timeline.get("slides", [])
        if isinstance(slide, dict) and slide.get("index") is not None
    }
    if set(timeline_slides) != set(reverse):
        raise SectionMappingError("timeline slide indexes no longer match script.json")
    for index, expected_ids in reverse.items():
        if timeline_slides[index].get("canonical_section_ids") != expected_ids:
            raise SectionMappingError(
                f"timeline slide {index} canonical_section_ids disagree with the map"
            )
    return report


def _validate_passed_video_qa(
    qa_report: Any,
    *,
    timeline_path: Path | None = None,
    bundle_dir: Path | None = None,
) -> dict[str, Any]:
    if not isinstance(qa_report, dict) or qa_report.get("schema_version") != VIDEO_QA_SCHEMA:
        raise SectionMappingError("Video QA report is missing the canonical paper2video_qa.v1 schema")
    findings = qa_report.get("findings")
    if not isinstance(findings, list):
        raise SectionMappingError("Video QA report has no findings array")
    computed_counts = {"error": 0, "warning": 0, "info": 0}
    blocking_warnings: list[str] = []
    for position, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict):
            raise SectionMappingError(f"Video QA finding {position} is not an object")
        severity = finding.get("severity")
        code = finding.get("code")
        if severity not in computed_counts or not isinstance(code, str) or not code:
            raise SectionMappingError(f"Video QA finding {position} has invalid severity/code")
        computed_counts[severity] += 1
        if severity == "warning" and code not in NON_BLOCKING_WARNING_CODES:
            blocking_warnings.append(code)
    counts = qa_report.get("counts")
    if not isinstance(counts, dict) or any(
        counts.get(severity) != count for severity, count in computed_counts.items()
    ):
        raise SectionMappingError(
            f"Video QA counts disagree with findings: expected {computed_counts}, got {counts}"
        )
    options = qa_report.get("options")
    if (
        not isinstance(options, dict)
        or options.get("strict") is not True
        or options.get("fail_on_warning") is not True
        or options.get("require_timeline") is not True
    ):
        raise SectionMappingError("Video QA was not run in strict timeline-required mode")
    canonical_passed = computed_counts["error"] == 0 and not blocking_warnings
    if qa_report.get("passed") is not canonical_passed:
        raise SectionMappingError("Video QA passed flag disagrees with canonical findings policy")
    if not canonical_passed:
        detail = ", ".join(blocking_warnings) or f"{computed_counts['error']} error(s)"
        raise SectionMappingError(f"Video QA report did not pass: {detail}")
    timeline_check = qa_report.get("timeline")
    if not isinstance(timeline_check, dict) or timeline_check.get("checked") is not True:
        raise SectionMappingError("Video QA report did not check timeline.json")
    if timeline_path is not None:
        inputs = qa_report.get("inputs")
        raw_input = inputs.get("timeline") if isinstance(inputs, dict) else None
        if not raw_input:
            raise SectionMappingError("Video QA report does not identify its timeline input")
        reported = Path(str(raw_input))
        if not reported.is_absolute():
            reported = (bundle_dir or timeline_path.parent) / reported
        if reported.resolve() != timeline_path.resolve():
            raise SectionMappingError(
                "Video QA report was produced from a different timeline; rerun QA after sealing"
            )
    return qa_report


def _require_qa_report_newer(
    qa_report_path: Path,
    paths: list[Path],
    bundle_dir: Path,
) -> None:
    try:
        report_mtime_ns = qa_report_path.stat().st_mtime_ns
        stale = sorted(
            {
                _bundle_relative(path, bundle_dir, "Video QA freshness input")
                for path in paths
                if path.resolve() != qa_report_path.resolve()
                and path.stat().st_mtime_ns >= report_mtime_ns
            }
        )
    except OSError as exc:
        raise SectionMappingError(f"cannot verify Video QA input freshness: {exc}") from exc
    if stale:
        raise SectionMappingError(
            "Video QA report is not newer than inspected/mapping inputs: "
            + ", ".join(stale[:12])
            + "; rerun strict QA after all timeline and media writes finish"
        )


def seal_video_qa_acceptance(
    bundle_dir: Path,
    *,
    qa_report_path: Path | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Write the Reel-only acceptance receipt after strict Video QA passes."""
    bundle_dir = bundle_dir.resolve()
    meta_dir = bundle_dir / "assets" / "meta"
    timeline_path = meta_dir / "timeline.json"
    qa_report_path = (qa_report_path or meta_dir / "reports" / "video_qa_report.json").resolve()
    out_path = (out_path or meta_dir / "reports" / "video_qa_acceptance.json").resolve()
    qa_report_relative = _bundle_relative(qa_report_path, bundle_dir, "Video QA report")
    _bundle_relative(out_path, bundle_dir, "Video QA acceptance output")

    mapping_report = validate_bundle_mapping_receipt(bundle_dir)
    timeline = read_json(timeline_path)
    qa_report = _validate_passed_video_qa(
        read_json(qa_report_path),
        timeline_path=timeline_path,
        bundle_dir=bundle_dir,
    )
    qa_inputs, qa_input_paths = build_qa_input_manifest(bundle_dir, qa_report)
    _require_qa_report_newer(
        qa_report_path,
        qa_input_paths
        + [
            meta_dir / "sections.json",
            meta_dir / "section_slide_map.json",
            meta_dir / "section_mapping_report.json",
            timeline_path,
        ],
        bundle_dir,
    )
    mapping_sealed_at = parse_utc_timestamp(
        mapping_report.get("sealed_at"),
        "section mapping receipt sealed_at",
    )
    qa_created_at = parse_utc_timestamp(qa_report.get("created_at"), "Video QA created_at")
    if qa_created_at < mapping_sealed_at:
        raise SectionMappingError(
            "Video QA predates the sealed timeline; rerun strict QA after timeline sealing"
        )
    authority_release = os.environ.get(AUTHORITY_RELEASE_ENV, "").strip()
    if authority_release and AUTHORITY_RELEASE_RE.fullmatch(authority_release) is None:
        raise SectionMappingError(
            f"invalid {AUTHORITY_RELEASE_ENV}: {authority_release!r}"
        )
    receipt = {
        "schema_version": QA_ACCEPTANCE_SCHEMA,
        "accepted_at": utc_now(),
        "timeline_sha256": json_digest(timeline),
        "mapping_report_sha256": json_digest(mapping_report),
        # Bind the exact bytes, not only the normalized canonical mapping.
        # Paper2Reel historically read this raw file and could therefore see
        # an unsealed extra key (notably ``title``) after Video QA.
        "section_slide_map_sha256": file_digest(
            meta_dir / "section_slide_map.json"
        ),
        "video_qa_report_sha256": json_digest(qa_report),
        "video_qa_report_path": qa_report_relative,
        "video_qa_created_at": qa_report.get("created_at"),
        "qa_inputs": qa_inputs,
    }
    if authority_release:
        receipt["authority_release_id"] = authority_release
    if receipt["timeline_sha256"] != mapping_report.get("timeline_sha256"):
        raise SectionMappingError("mapping receipt and timeline disagree before QA acceptance")
    write_json_atomic(out_path, receipt)
    return receipt


def validate_video_qa_acceptance(
    bundle_dir: Path,
    *,
    acceptance_path: Path | None = None,
) -> dict[str, Any]:
    """Require a passed QA receipt tied to the currently sealed timeline."""
    bundle_dir = bundle_dir.resolve()
    meta_dir = bundle_dir / "assets" / "meta"
    mapping_report = validate_bundle_mapping_receipt(bundle_dir)
    timeline = read_json(meta_dir / "timeline.json")
    acceptance_path = (
        acceptance_path or meta_dir / "reports" / "video_qa_acceptance.json"
    ).resolve()
    _bundle_relative(acceptance_path, bundle_dir, "Video QA acceptance receipt")
    receipt = read_json(acceptance_path)
    if not isinstance(receipt, dict) or receipt.get("schema_version") != QA_ACCEPTANCE_SCHEMA:
        raise SectionMappingError(
            "video_qa_acceptance.json is missing; seal it only after strict Video QA passes"
        )
    receipt_release = receipt.get("authority_release_id")
    if receipt_release is not None and (
        not isinstance(receipt_release, str)
        or AUTHORITY_RELEASE_RE.fullmatch(receipt_release) is None
    ):
        raise SectionMappingError("Video QA acceptance has an invalid authority_release_id")
    expected_release = os.environ.get(AUTHORITY_RELEASE_ENV, "").strip()
    if expected_release:
        if AUTHORITY_RELEASE_RE.fullmatch(expected_release) is None:
            raise SectionMappingError(
                f"invalid {AUTHORITY_RELEASE_ENV}: {expected_release!r}"
            )
        if receipt_release != expected_release:
            raise SectionMappingError(
                "Video QA acceptance authority_release_id does not match the active "
                "Reel runtime authority release"
            )
    raw_qa_report_path = receipt.get("video_qa_report_path")
    if not isinstance(raw_qa_report_path, str) or not raw_qa_report_path:
        raise SectionMappingError("Video QA acceptance does not identify its QA report")
    qa_report_path = (bundle_dir / raw_qa_report_path).resolve()
    _bundle_relative(qa_report_path, bundle_dir, "accepted Video QA report")
    qa_report = _validate_passed_video_qa(read_json(qa_report_path))
    qa_inputs, _qa_input_paths = build_qa_input_manifest(bundle_dir, qa_report)
    expected = {
        "timeline_sha256": json_digest(timeline),
        "mapping_report_sha256": json_digest(mapping_report),
        "section_slide_map_sha256": file_digest(
            meta_dir / "section_slide_map.json"
        ),
        "video_qa_report_sha256": json_digest(qa_report),
    }
    stale = [name for name, digest in expected.items() if receipt.get(name) != digest]
    if stale:
        raise SectionMappingError(
            "Video QA acceptance is stale for " + ", ".join(stale) + "; rerun strict QA and reseal"
        )
    if receipt.get("qa_inputs") != qa_inputs:
        raise SectionMappingError(
            "Video QA acceptance is stale because an inspected media/input artifact changed; "
            "rerun strict QA and reseal"
        )
    return receipt


def canonical_viewer_section_map(bundle_dir: Path) -> dict[str, list[int]]:
    """Return only acceptance-sealed canonical keys plus a fixed title map."""
    bundle_dir = bundle_dir.resolve()
    validate_video_qa_acceptance(bundle_dir)
    meta_dir = bundle_dir / "assets" / "meta"
    canonical = canonical_section_records(read_json(meta_dir / "sections.json"))
    canonical_ids = [section["id"] for section in canonical]
    slides = script_slide_records(
        read_json(bundle_dir / "assets" / "audio" / "script.json")
    )
    mapping = normalize_existing_mapping(
        read_json(meta_dir / "section_slide_map.json"),
        slides,
        allowed_section_ids=set(canonical_ids),
    )
    validate_final_script_mapping(canonical, slides, mapping)
    return {
        "title": list(range(1, len(slides) + 1)),
        **{section_id: list(mapping[section_id]) for section_id in canonical_ids},
    }
