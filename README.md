# shotspec

Turn any screenshot into a **measured design spec**, so reproducing a UI is
driven by measurement instead of eyeballing.

## Why

When a vision model `Read`s a screenshot it is **downscaled** (~1568px long edge)
and perceived holistically. Exact colors, sizes, radii, and soft details
(shadows, hairlines) are lost — and the model tends to measure only the elements
it happened to notice, eyeballing the rest. shotspec replaces impression with
measurement.

## Install

Pure Python — needs **Pillow** and **numpy** only.

```sh
git clone https://github.com/alikimovich/shotspec.git ~/dev/shotspec
python3 -m pip install --user Pillow numpy
# put it on PATH:
printf '#!/bin/sh\nexec python3 %s/shotspec.py "$@"\n' "$HOME/dev/shotspec" > ~/.local/bin/shotspec
chmod +x ~/.local/bin/shotspec
```

## Claude skill

`skill/SKILL.md` is the companion [Claude Code](https://claude.com/claude-code) skill
that drives the whole loop — measure, then either **reconcile the measurements with
your project's design system** (match each element to a real component + tokens) or, if
there's no design system, emit a geometry-exact static clone and run the numeric diff.
Install it by symlinking (or copying) into your skills dir:

```sh
ln -s ~/dev/shotspec/skill ~/.claude/skills/shotspec
```

## Commands

### `tile` — beat the downscale
Slice the image into full-resolution tiles (each ≤ max-edge) plus a coordinate
map, so a vision model can inspect every region at native sharpness.

```sh
shotspec tile shot.png --out shot_tiles --max-edge 1400 --overlap 0.12
```
Read each `shot_tiles/tile_*.png` to identify objects and read text crisply;
`tiles.json` maps every tile back to original pixel coordinates.

### `spec` — recursively segment + measure → nested JSON tree
Detects the background and segments connected components, **recursing into solid
containers** (cards, pills, chips) so nested children — icons, titles, flags — are
measured too. Text fragments are consolidated into clean line nodes.

```sh
shotspec spec shot.png --scale 3 --out shot.spec.json
```
`--scale` = device pixel ratio (iOS ≈ **3**, retina **2**, web **1**). Omit it
(or pass `0`) to **auto-detect** from the pixel size and filename (`@2x`/`@3x`
hints, or matching a known logical width). `bbox_pt = bbox_px / scale`. Tuning:
`--threshold` (fg/bg distance), `--min-area`, `--cap-max` (max text cap-height px),
`--max-depth`. Multi-part glyphs (gift/flag/chevron) are auto-merged into one icon.

**Faint-border container recovery (on by default):** containers whose fill ≈ the
background (white cards, dashed empty-states, input outlines, chips, stadium pills)
are invisible to the fg/bg segmentation. A second pass finds them by splitting each
row/column of low-threshold edge pixels into the individual straight sides it contains
(dash-tolerant, so a stack of fields sharing one left edge resolves into one box each
instead of a single tall column), assembling them into rectangles, and nesting them
into the tree (`"from_border_scan": true`) — including boxes inside other boxes. Tune
with `--border-threshold` (gradient sensitivity, default 4) or disable with
`--no-borders`. Remaining hard cases: very coarse dashes (gaps > ~12px at native res)
and boxes whose straight sides are shorter than ~3% of the image; a shadow-separated
card reports its border as ~the background color (its white fill is what makes it
visible).

Per shape: `bbox_pt`, `fill` (region-mode), `radius_pt`, `border`, `shadow`,
`kind` (circle/rounded_rect/rect), nested `children`. Per text line: `bbox_pt`,
`font_pt`, `color` (ink measured against the known container bg). Icons are tagged
`icon`. Colors use region/ink modes, never single pixels.

### `annotate` — verify the spec before building
Draws every measured box back onto the image so you can confirm the segmentation
is faithful (right element, right size) before generating any code.

```sh
shotspec annotate shot.spec.json --out shot.annotated.png
```

### `diff` — quantitative verification
Score a render against the original and rank the worst regions, so the build
loop is numeric, not visual.

```sh
shotspec diff original.png render.png --out diff_heatmap.png --grid 12 --top 8
```
Render must be the **screen content at the original's pixel size** (no device
frame) for the diff to align. `0` = identical; lower is closer.

### `color` — region-mode sampling
```sh
shotspec color shot.png 80 1530 250 510 --radius 8
```
Most-common color in a small region around each point — avoids the single-pixel
mistakes that land on anti-aliased edges.

## Tests

```sh
python3 tests/selftest.py
```
Synthesizes images with known ground truth (card/circle/button/text at known
positions, sizes, colors) and asserts the measurements come back within
tolerance — plus `guess_scale` units and a render-vs-itself diff of `0.00`.
29 checks; exits non-zero on any failure.

## Limits (honest)

- **Font family is not measurable from pixels** — resolve by context (iOS → SF
  Pro, Android → Roboto). cap-height and weight *are* measured.
- **Text inside a colored container** (card, pill) is swallowed by the parent
  shape — single-level segmentation. Read the tile for that text/color. Recursive
  per-container segmentation is a future addition.
- `weight_hint` is a coarse stroke-density proxy, low confidence.
- Segmentation needs threshold tuning on busy/low-contrast UIs (`--threshold`,
  `--min-area`).

## Recommended pipeline

`tile` → read tiles (text + icon identity) → `spec` (measure) → `annotate`
(verify the overlay; re-spec with tuned flags if needed). The spec is the product —
**measured ground truth for every element's geometry, color, and type.**

What you build from it depends on the project:

- **With a design system** (component library + tokens): reconcile the measurements
  with it — map each element to a real component and snap each measured value to the
  nearest token, so the output is idiomatic, interactive code (real inputs, buttons,
  nav) rather than divs. The design system is the source of truth for final values;
  the measurements identify the component/variant and flag where the mock diverges.
- **Without one**: render the measured spec however you like and use `diff` against
  the original as a numeric check (residual floor is font substitution + approximated
  icons, which aren't fixable from a raster).

The `shotspec` Claude skill (`skill/SKILL.md`) drives this — defaulting to the
design-system reconciliation when one is present.
