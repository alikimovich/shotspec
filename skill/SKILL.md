---
name: shotspec
description: Rebuild a UI from a screenshot by MEASURING it instead of eyeballing it. shotspec is a measurement engine — it extracts exact ground-truth values (positions, sizes, spacing, radii, colors, font sizes) by defeating vision downscaling via full-res tiling + programmatic segmentation, into a spec. You then reconcile that spec with the project's design system: match each measured element to a real component + tokens, so the output is idiomatic, interactive code (real inputs/buttons/nav), not divs. If there is no design system, build from the spec directly and use `diff` as a numeric check. Use whenever rebuilding, cloning, converting, or "make this in code" from a screenshot/app screen/UI image where fidelity matters. Triggers on "rebuild this screen", "turn this screenshot into code", "clone this UI with our components", "match the original exactly".
---

# shotspec — measure first, then build

A vision `Read` of a screenshot is **downscaled (~1568px)** and perceived
holistically, so exact colors/sizes/spacing/radii/shadows are lost and only
noticed elements get measured. shotspec is a **measurement engine**: it extracts
the screen's ground-truth values (positions, sizes, spacing, radii, colors, font
sizes) by defeating the downscale, into a spec. **The spec is the product** — what
you build from it is up to you and the project.

CLI: `shotspec` (on PATH; = `python3 ~/dev/shotspec/shotspec.py`). Deps: Pillow + numpy.

## What to do with the spec

You ALWAYS measure first (steps 1–4). Then:

- **If the project has a design system** (component library + tokens — look for
  `DESIGN.md`, a `components/` dir, a token file, Storybook): **reconcile the spec with
  it** (step 5). The measurements are *input to component matching*, not the artifact —
  you emit real components + tokens, and the system is the source of truth for final
  values. This is the default; produces idiomatic, interactive code.
- **If there is no design system**: build from the spec directly (place each element at
  its measured value, fill text/icons/font) and use `shotspec diff` as a numeric check.
  See "No design system" at the end.

## Pipeline — run in order

### 1. Scale
Infer device pixel ratio: iOS app shot ≈ **3**, retina **2**, web **1**.
`sips -g pixelWidth -g pixelHeight <img>` ÷ logical width confirms it. Use as `--scale`.

### 2. Tile + read (get text + identify icons)
```sh
shotspec tile <img> --out <dir>
```
Read every `<dir>/tile_*.png` at full resolution. This is the ONLY reliable source
of the **exact text copy** and what each **icon** depicts. Record the text for each
region and the icon glyph names; `tiles.json` maps tiles to original coords.

### 3. Spec — measure into a nested tree
```sh
shotspec spec <img> --scale <N> --out <img>.spec.json
```
Recursive: containers carry their measured `children`. Each node has `bbox_pt`,
`fill`/`color`, `radius_pt`, `border`, `shadow`, and text nodes have `font_pt`.
Faint, near-background containers (white cards, input outlines, **chips**, **stadium
pills**, **dashed empty-states**) are recovered automatically and tagged
`"from_border_scan": true` — including **boxes nested inside other boxes** and a
**left-aligned stack of fields sharing one x-column** (each split into its own
container, not merged into one tall box). You no longer hand-add these; trust the
measured `bbox_pt`/`radius` over what you'd eyeball (a chip that hugs its avatar+name
will be ~137pt wide, not half the card). A shadow-separated card's `border` reads ~bg,
so render it by its fill (+ a subtle shadow), not the border color. Genuinely hard
cases that may still slip: very coarse dashes (gap > ~12px at native res) and a box
whose straight sides are shorter than ~3% of the image. Tune with `--border-threshold`
(gradient sensitivity) or disable with `--no-borders`.

### 4. Annotate — VERIFY before building (don't skip)
```sh
shotspec annotate <img>.spec.json --out <img>.annotated.png
```
Read the overlay. Confirm every box bounds the right element at the right size
(common things to check: a flag/avatar isn't oversized, text lines aren't merged
across columns, icons are tagged `icon` not `text`). Known minor: in a menu/nav row
with a **leading icon** (icon + label on one line), the fine default labeling can fold
the icon's x into the label's text bbox — when filling, start the label text after the
icon at its own column, not at the merged node's left edge. If something is off, re-run
`spec` with tuned flags: `--threshold` (fg/bg distance), `--min-area`, `--cap-max`
(max text height px), `--max-depth`, `--label-edge` (raise it — e.g. 1500 — for finer
labeling that recovers very thin / low-contrast labels the default coarser pass drops).
Iterate until the overlay is faithful.

---

### 5. Reconcile the spec with the design system

Once the spec is faithful, match it to the project's components and tokens — don't
emit absolutely-positioned divs:

1. **Learn the system.** Read its `DESIGN.md` / token file / component dir. Note the
   token scales (space, radius, type sizes, control heights, colors) and each
   component's props/variants. This is your vocabulary.
2. **Map every measured element to a component + tokens.** Walk the spec tree and for
   each node pick the component it is, using the measured geometry to choose the
   variant and the nearest token:
   - measured fill/borders → the nearest color tokens;
   - measured radius / control height / font size / spacing → the nearest
     `--radius-*` / `--control-height-*` / `--text-*` / `--space-*` token;
   - a measured container with children → the layout primitive (`Card`, `Stack`,
     `Cluster`, `Field`, `Sidebar`) that produces that arrangement.
   Read the tiles for the real **text copy** and **icon identity** (map icons to the
   system's icon set by name).
3. **Snap, don't transcribe.** Emit the token, not the measured px. When a measured
   value sits between two tokens, pick the nearer and **say so**; when it's clearly off
   the scale, that's a finding to surface, not a magic number to inline.
4. **Build idiomatic, interactive code.** Real form controls, buttons, and nav links;
   hover/focus/active come from the components. Lay out with the system's primitives at
   its content width — not absolute positioning. Honor the system's rules (e.g. "no raw
   px/hex/svg in routes; go through tokens and the Icon component").
5. **Verify by rendering, then by review.** Render the page in the project (its dev
   server / build), screenshot at the asset's logical size, and `shotspec diff` against
   the original to catch gross geometry misses. But the bar is **"correct component,
   correctly configured, divergences flagged"** — a font/anti-alias delta vs the mock is
   expected and fine (the system's font/tokens win). Don't chase the pixel diff here.
6. **Report the mapping**: element → component(+variant) → tokens used, and every place
   the mock diverged from the system (and which you followed).

Anti-patterns: hard-coding measured px/hex when a token exists; emitting absolute-
positioned divs; **adding an element that isn't in the spec or the tile** (e.g. copying
an icon from a similar component elsewhere — if the measured button has no icon child,
it has no icon); silently reproducing a mock value that's off the token scale.

---

## No design system — build from the spec directly

When the repo has no component library/tokens, the spec is your ground truth: build
the screen yourself (absolutely-positioned elements at each `bbox_pt`, with the measured
`fill`/`radius_pt`/`border`/`shadow`; children are relative to their container; text
carries `font_pt`/`color` and an inferred `data-align` — honor it). Fill real copy and
inline-SVG icons from the tiles; set only the font family/weight (size/color/position
are measured). Don't move or resize a measured box — if a value looks wrong, fix it in
step 4. A long low-contrast sentence inside a light box (empty-state) comes back as ONE
centered node at its true ink extent — trust its `data-align`.

Then verify numerically. Render at the asset's exact pixel size and diff:
```sh
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --disable-gpu \
  --hide-scrollbars --force-device-scale-factor=<N> --window-size=<Wpt>,<Hpt> \
  --screenshot=render.png "file://<abs render.html>"
shotspec diff <img> render.png --out diff.png --grid 12 --top 8
```
Residual on glyph edges = the font-substitution floor (acceptable). Residual on a
shape/position = a real miss → fix the spec (step 4) or the fill.

**Stop the loop — hard budget:** at most **6 diff passes**, and stop EARLY as soon as
ANY of: the last pass gained **< 0.3 absolute / < 10% relative**; the worst regions are
all **glyph edges / avatar / approximated icons** (the unfixable font/asset floor); or
the score is already low for the content (**< 1.5** dense web, **< 5** busy/gradient).
If it isn't dropping, STOP and report the floor — don't grind passes chasing an
unfixable font-substitution residual.

## Notes
- `shotspec color <img> x y --radius 8` = region-mode color spot-check.
- Honest limits in `~/dev/shotspec/README.md` (font family not measurable; very
  busy UIs need threshold tuning).
