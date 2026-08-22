# Standalone pptx2video bridge

Paper2Video delegates an existing or edited native PPTX to the independently
maintained [`ai-nuts/pptx2video`](https://github.com/ai-nuts/pptx2video)
skill and CLI. This skill does not copy or vendor that package's runtime.

Install `ppt-master` first, then install the standalone `pptx2video` skill and
its compatible 0.5.x public CLI runtime:

```bash
npx skills add hugohe3/ppt-master --skill ppt-master
npx skills add ai-nuts/pptx2video --skill pptx2video
python -m pip install \
  'pptx2video[svg] @ git+https://github.com/ai-nuts/pptx2video.git@v0.5.0'
python -m playwright install chromium
pptx2video --version
```

For every native-animation video, Paper2Video must explicitly invoke the
installed `/pptx2video` skill and then execute its public CLI. Calling a
low-level module from the same Python package does not satisfy this delegation
contract. Paper2Video has no repository-relative runtime source path.

Verify Python, native rendering, and SVG browser dependencies:

```bash
pptx2video doctor --svg
```

Render into a new output directory:

```bash
pptx2video render <deck.pptx> <new-video-bundle> --resolution 1080p
```

The output directory must not already exist. Treat a zero exit status as valid
only because the standalone CLI itself requires strict QA with zero errors and
zero warnings. For native animation, publish the CLI output's `video.pptx`; it
is the normalized deck used by the renderer. Never publish the input deck over
it, and never replace the CLI with `python -m pptx2video.render_video`, which is
a lower-level module that bypasses the standalone protocol orchestration and
its complete QA contract. For authoring protocol, conflict resolution, and
advanced flags, use the installed `/pptx2video` skill and its references in the
standalone repository.
