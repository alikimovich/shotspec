---
name: shotspec
description: Rebuild a UI from a screenshot by MEASURING it instead of eyeballing it. shotspec is a measurement engine — it extracts exact ground-truth values (positions, sizes, spacing, radii, colors, font sizes) by defeating vision downscaling via full-res tiling + programmatic segmentation. Then EITHER reconcile those measurements with the project's design system (match each element to a real component + tokens; the default when a component library / DESIGN.md / tokens exist — produces idiomatic, interactive code) OR, with no design system, emit a geometry-exact static clone and run the numeric diff loop. Use whenever rebuilding, cloning, converting, or "make this in code" from a screenshot/app screen/UI image where fidelity matters. Triggers on "rebuild this screen", "turn this screenshot into code", "clone this UI with our components", "match the original exactly".
---

# shotspec — measure first, then build

A vision `Read` of a screenshot is **downscaled (~1568px)** and perceived
holistically, so exact colors/sizes/spacing/radii/shadows are lost and only
noticed elements get measured. shotspec is a **measurement engine**: it extracts
the screen's ground-truth values (positions, sizes, spacing, radii, colors, font
sizes) by defeating the downscale. **The measured spec is the product — not the
HTML it can emit.** The `scaffold` command's absolutely-positioned divs are a
*verification render*, not the thing you ship.

CLI: `shotspec` (on PATH; = `python3 ~/dev/shotspec/shotspec.py`). Deps: Pillow + numpy.

## Output contract — what you do with the measurements

You ALWAYS measure first (steps 1–4 below). What you build from the measurements
depends on the project:

**Mode A — reconcile with a design system (default whenever the project has one).**
The repo has a component library / tokens (look for `DESIGN.md`, a `components/`
dir, a token file, Storybook). Then the measurements are **input to component
matching, not a final artifact**:
- Map each measured element to the project's real component (`<Button>`, `<Input>`,
  `<Field>`, `<Card>`, `<NavItem>`, `<Badge>`, …) and its tokens. Dimensions
  disambiguate variants (a 36px dark pill = primary button md; a 40px flag-pill =
  the currency picker).
- **The design system is the source of truth for final values.** A measured 38.5px
  amount snaps to the `--text-display` token (36px); a measured 18px radius snaps to
  `--radius-lg` (14px). Use the measurement to pick the right token/variant, then let
  the token render — do NOT hard-code the measured px.
- **Flag divergence** instead of silently matching: "the mock's input padding reads
  ~18px; the closest token is `--space-4` (16px) — using the token." Real gaps between
  the mock and the system are findings, not values to reproduce.
- Output is **idiomatic code using the real components** — interactive and accessible
  for free (real `<input>`, `<button>`, nav links, hover/focus). Never absolutely-
  positioned divs, never magic px/hex when a token exists.
- **Only invent geometry the system can't express.** If no component matches, then and
  only then drop to a measured-value element — and say so.

**Mode B — static clone (no design system; one-off pixel reproduction).** Build the
geometry-exact scaffold and run the numeric diff loop. Goal bar: **colors, sizes and
spacing match exactly**; substitute font and approximated icons are acceptable,
nothing else. (This is the original pipeline; steps 5–6 below.)

If unsure which mode, look for a design system first; default to Mode A when one exists.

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

## Mode A — reconcile the spec with the design system

Once the spec is faithful, **do not scaffold divs.** Match it to the project's
components and tokens:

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

## Mode B — static clone (only when there is no design system)

### 5. Scaffold — geometry-exact HTML
```sh
shotspec scaffold <img>.spec.json --out <img>.scaffold.html
```
Produces absolute-positioned divs at every measured position/size, with measured
fills/radii/borders/shadows. It contains `{{text:N}}` placeholders and
`<!--{{icon:N}}-->` slots. Open it and **fill in**:
- Replace each `{{text:N}}` with the real copy from the tiles. Keep it in the box;
  set only `font-family` + `font-weight` (size/color/position are already measured).
- Replace each `{{icon:N}}` with an inline SVG sized to its box (approximations OK).
- Set the font stack by context (iOS → `-apple-system, 'SF Pro Text'`); don't
  over-bold — substitute fonts render heavier than SF Pro at the same weight.
**Do NOT move or resize any box** — positions/sizes are measured truth. If a value
looks wrong, fix it in step 4, not by nudging here. Children are positioned
**relative to their container** and text carries an inferred `data-align`
(`text-align` is already set) — keep both; don't convert coordinates or re-align.
A long low-contrast sentence inside a light box (e.g. an empty-state) is now
re-scanned at a lower threshold and rebuilt as ONE text node at its true ink extent,
so its `data-align` (often `center`) is reliable — trust it; just drop the full
sentence copy into that node. (If you ever see such a line still split, the rescan
missed it — fill the whole sentence into the node nearest the box center.)

### 6. Diff loop — quantitative
Render the filled scaffold at the asset's exact pixel size (no device frame in the
diffed output):
```sh
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --disable-gpu \
  --hide-scrollbars --force-device-scale-factor=<N> --window-size=<Wpt>,<Hpt> \
  --screenshot=render.png "file://<abs scaffold.html>"
shotspec diff <img> render.png --out diff.png --grid 12 --top 8
```
Read the worst-region list + heatmap. Residual concentrated on glyph edges = the
font-substitution floor (acceptable). Residual on a shape/position = a real miss →
fix the spec (step 4) or the fill (step 5).

**Stop the loop — hard budget (do not exceed):** iterate at most **6 diff passes**,
and stop EARLY (don't spend the budget for its own sake) as soon as ANY of:
- the last pass improved the score by **< 0.3 absolute or < 10% relative** — you've hit
  the floor, more passes just churn tokens;
- the worst regions are all **glyph edges, the avatar/photo, or approximated icons** —
  that residual is the font/asset-substitution floor and is **unfixable** here, so stop
  even if the absolute score isn't tiny;
- the score is already low for the content (rough guide: **< 1.5** dense web, **< 5**
  busy/dark/gradient screens — gradients can't be measured, so they floor higher).

Record the score at each pass; if it isn't dropping, STOP and report the floor — do not
keep re-rendering. (This guard exists because the open-ended "until it stops dropping"
wording let a model grind 160+ tool calls chasing an unfixable font-substitution residual.)

## Notes
- A device frame, if wanted, wraps the `#screen` element — keep `#screen` itself at
  the logical `size_pt` so it still diffs cleanly.
- `shotspec color <img> x y --radius 8` = region-mode color spot-check.
- Honest limits in `~/dev/shotspec/README.md` (font family not measurable; very
  busy UIs need threshold tuning).
