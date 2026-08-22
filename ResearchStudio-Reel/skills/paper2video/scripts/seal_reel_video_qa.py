#!/usr/bin/env python3
"""Seal a Reel-only acceptance receipt after strict Video QA passes."""

from __future__ import annotations

import argparse
from pathlib import Path

from section_mapping_contract import (
    SectionMappingError,
    seal_video_qa_acceptance,
    validate_video_qa_acceptance,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle_dir", type=Path)
    parser.add_argument("--qa-report", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Revalidate the current receipt and all QA-inspected inputs without writing.",
    )
    args = parser.parse_args()
    if args.validate_only:
        if args.qa_report is not None:
            parser.error("--qa-report cannot be used with --validate-only")
        receipt = validate_video_qa_acceptance(
            args.bundle_dir,
            acceptance_path=args.out,
        )
        print(
            "[seal_reel_video_qa] validated accepted timeline "
            + receipt["timeline_sha256"][:12]
        )
        return 0
    receipt = seal_video_qa_acceptance(
        args.bundle_dir,
        qa_report_path=args.qa_report,
        out_path=args.out,
    )
    print(
        "[seal_reel_video_qa] accepted timeline "
        + receipt["timeline_sha256"][:12]
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SectionMappingError as exc:
        raise SystemExit(f"[seal_reel_video_qa] {exc}") from exc
