from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


def load_script_module(name: str) -> ModuleType:
    path = SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"paper2video_test_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def prepare_audio_dir(tmp_path: Path) -> tuple[Path, str, str]:
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    hashed_id = "section-0001"
    hashed_filename = "section-0001-7927feb8662a.mp3"
    legacy_id = "section-0002"
    (audio_dir / hashed_filename).write_bytes(b"hashed audio")
    (audio_dir / f"{legacy_id}.mp3").write_bytes(b"legacy audio")
    (audio_dir / "manifest.json").write_text(
        json.dumps(
            {
                "sections": [
                    {
                        "id": hashed_id,
                        "file": hashed_filename,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return audio_dir, hashed_id, legacy_id


def test_generate_visual_cues_resolves_hashed_manifest_and_legacy_audio(
    tmp_path: Path,
    monkeypatch,
) -> None:
    module = load_script_module("generate_visual_cues")
    audio_dir, hashed_id, legacy_id = prepare_audio_dir(tmp_path)
    probed: list[Path] = []

    def fake_probe(path: Path) -> float:
        probed.append(path)
        return 2.5 if path.name.startswith(hashed_id + "-") else 3.5

    monkeypatch.setattr(module, "probe_duration", fake_probe)
    sections = [
        module.Section(index=1, sid=hashed_id, heading="One", text="First section."),
        module.Section(index=2, sid=legacy_id, heading="Two", text="Second section."),
    ]

    durations = module.load_durations(
        sections,
        audio_dir,
        estimate=False,
        words_per_minute=145.0,
    )

    assert durations == {hashed_id: 2.5, legacy_id: 3.5}
    assert [path.name for path in probed] == [
        "section-0001-7927feb8662a.mp3",
        "section-0002.mp3",
    ]


def test_plan_tts_rate_resolves_hashed_manifest_and_legacy_audio(
    tmp_path: Path,
    monkeypatch,
) -> None:
    module = load_script_module("plan_tts_rate")
    audio_dir, hashed_id, legacy_id = prepare_audio_dir(tmp_path)
    script_json = tmp_path / "script.json"
    script_json.write_text(
        json.dumps(
            {
                "sections": [
                    {"id": hashed_id, "text": "First section."},
                    {"id": legacy_id, "text": "Second section."},
                ]
            }
        ),
        encoding="utf-8",
    )
    probed: list[Path] = []

    monkeypatch.setattr(module, "find_ffmpeg_pair", lambda **_kwargs: (None, None))

    def fake_probe(path: Path, _ffmpeg: str | None, _ffprobe: str | None) -> float:
        probed.append(path)
        return 4.0 if path.name.startswith(hashed_id + "-") else 5.0

    monkeypatch.setattr(module, "probe_duration", fake_probe)

    total, details = module.speech_seconds_from_audio(script_json, audio_dir)

    assert total == 9.0
    assert [Path(detail["file"]).name for detail in details] == [
        "section-0001-7927feb8662a.mp3",
        "section-0002.mp3",
    ]
    assert [detail["seconds"] for detail in details] == [4.0, 5.0]
    assert [path.name for path in probed] == [
        "section-0001-7927feb8662a.mp3",
        "section-0002.mp3",
    ]
