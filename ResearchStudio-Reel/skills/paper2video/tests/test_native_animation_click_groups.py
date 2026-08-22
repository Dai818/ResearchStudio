from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from zipfile import ZipFile


SKILL_PATH = Path(__file__).resolve().parents[1] / "SKILL.md"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"


def require_module(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise unittest.SkipTest(
            f"optional test dependency is unavailable: {name}"
        ) from exc


def _timing_xml(shape_ids: list[str]) -> str:
    rows: list[str] = []
    next_id = 4
    for index, shape_id in enumerate(shape_ids):
        wrapper_id = next_id
        effect_id = next_id + 1
        behavior_id = next_id + 2
        next_id += 3
        rows.append(
            f"""
            <p:par>
              <p:cTn id="{wrapper_id}" fill="hold">
                <p:stCondLst><p:cond delay="{index * 900}"/></p:stCondLst>
                <p:childTnLst>
                  <p:par>
                    <p:cTn id="{effect_id}" presetID="10" presetClass="entr"
                           presetSubtype="0" fill="hold" nodeType="afterEffect">
                      <p:stCondLst><p:cond delay="0"/></p:stCondLst>
                      <p:childTnLst>
                        <p:animEffect transition="in" filter="fade">
                          <p:cBhvr>
                            <p:cTn id="{behavior_id}" dur="400"/>
                            <p:tgtEl><p:spTgt spid="{shape_id}"/></p:tgtEl>
                          </p:cBhvr>
                        </p:animEffect>
                      </p:childTnLst>
                    </p:cTn>
                  </p:par>
                </p:childTnLst>
              </p:cTn>
            </p:par>
            """
        )
    return f"""
      <p:timing xmlns:p="{P_NS}">
        <p:tnLst>
          <p:par>
            <p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot">
              <p:childTnLst>
                <p:seq concurrent="1" nextAc="seek">
                  <p:cTn id="2" dur="indefinite" nodeType="mainSeq">
                    <p:childTnLst>
                      <p:par>
                        <p:cTn id="3" fill="hold">
                          <p:stCondLst><p:cond delay="indefinite"/></p:stCondLst>
                          <p:childTnLst>{''.join(rows)}</p:childTnLst>
                        </p:cTn>
                      </p:par>
                    </p:childTnLst>
                  </p:cTn>
                </p:seq>
              </p:childTnLst>
            </p:cTn>
          </p:par>
        </p:tnLst>
      </p:timing>
    """


def write_all_zero_badge_deck(path: Path) -> list[str]:
    pptx = require_module("pptx")
    etree = require_module("lxml.etree")
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shape_ids: list[str] = []
    for index in range(4):
        shape = slide.shapes.add_textbox(
            914400,
            457200 + index * 914400,
            7315200,
            685800,
        )
        shape.text = f"Animated item {index + 1}"
        shape_ids.append(str(shape.shape_id))
    presentation.save(path)

    slide_part = "ppt/slides/slide1.xml"
    temporary = path.with_suffix(".timing.pptx")
    with ZipFile(path) as source, ZipFile(temporary, "w") as destination:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == slide_part:
                root = etree.fromstring(data)
                root.append(etree.fromstring(_timing_xml(shape_ids).encode("utf-8")))
                data = etree.tostring(
                    root,
                    xml_declaration=True,
                    encoding="UTF-8",
                    standalone=True,
                )
            destination.writestr(info, data)
    temporary.replace(path)
    return shape_ids


class NativeAnimationClickGroupTests(unittest.TestCase):
    def test_ppt_export_fallback_is_on_click(self) -> None:
        contract = require_module(
            "skills.paper2video.scripts.ppt_options_contract"
        )
        self.assertEqual(
            contract.export_flags_from_options({"ppt_animation": "fade"}),
            ["-t fade", "-a fade", "--animation-trigger on-click"],
        )

    def test_skill_route_requests_numbered_powerpoint_badges(self) -> None:
        skill = SKILL_PATH.read_text(encoding="utf-8")
        dispatch = skill.split("## Mandatory Render Dispatch", 1)[1].split(
            "## Route A Output Contract", 1
        )[0]
        self.assertIn("invoke the installed `/pptx2video` skill", dispatch)
        self.assertIn("pptx2video render <pptx> <fresh-dir>", dispatch)
        self.assertIn("Do not substitute `python -m pptx2video.render_video`", dispatch)
        command = skill.split(
            'pptx2video render "$VIDEO_SLIDES/video_protocol_source.pptx"',
            1,
        )[1].split("```", 1)[0]
        self.assertIn("--click-group-policy normalize", command)
        self.assertNotIn("--click-group-policy preserve", command)
        self.assertIn('test -f "$PPTX2VIDEO_STAGE/video.pptx"', command)
        self.assertIn('Require `frame_source: "pptx"`', skill)
        self.assertIn('`frame_source: "svg"` is a', skill)
        self.assertIn(
            "never replace it with the source deck or with a later",
            skill,
        )

    def test_normalizer_turns_four_automatic_zero_badges_into_one_to_four(
        self,
    ) -> None:
        editable_pptx = require_module("pptx2video.editable_pptx")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "all-zero-badges.pptx"
            output = root / "numbered-badges.pptx"
            shape_ids = write_all_zero_badge_deck(source)

            report = editable_pptx.normalize_animation_click_groups(
                source,
                output,
                policy="normalize",
            )

            slide = report["slides"][0]
            self.assertEqual(report["changed_slide_count"], 1)
            self.assertEqual(report["changed_trigger_count"], 4)
            self.assertEqual(slide["old_group_count"], 1)
            self.assertEqual(slide["new_group_count"], 4)
            self.assertEqual(
                [group["badge"] for group in slide["groups"]],
                [1, 2, 3, 4],
            )
            self.assertEqual(
                [group["shape_ids"] for group in slide["groups"]],
                [[shape_id] for shape_id in shape_ids],
            )
            self.assertEqual(
                [group["triggers"] for group in slide["groups"]],
                [["clickEffect"]] * 4,
            )


if __name__ == "__main__":
    unittest.main()
