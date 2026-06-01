#!/usr/bin/env python3
"""
shotspec — turn any screenshot into a measured design spec, then into a
geometry-exact HTML scaffold.

The problem: when a vision model `Read`s a screenshot it is downscaled
(~1568px long edge) and perceived holistically, so exact colors, sizes,
radii, spacing and soft details are lost — and the model eyeballs whatever
it didn't measure. shotspec replaces impression with measurement.

  tile      slice into full-res tiles (+ coord map) so text/objects can be
            read without downscale loss.
  spec      recursively segment the image into a tree of objects and measure
            each one (bbox, fill, radius, border, shadow, text metrics) -> JSON.
  annotate  draw the measured boxes back onto the image -> verify the spec
            BEFORE building anything.
  scaffold  emit absolute-positioned HTML from the spec, so size & spacing
            match by construction; you fill text + icon SVGs + font.
  diff      pixel-diff a render vs the original, score it, rank worst regions.
  color     region-mode color sampling at a point.

Deps: Pillow + numpy only.
"""
import argparse, json, os, sys, math
from collections import Counter
import numpy as np
from PIL import Image, ImageDraw


# ---------------------------------------------------------------- io helpers
def load_rgb(path):
    im = Image.open(path).convert("RGBA")
    arr = np.asarray(im).astype(np.float32)
    rgb, a = arr[..., :3], arr[..., 3:4] / 255.0
    return (rgb * a + 255.0 * (1 - a)).astype(np.uint8)


def hexstr(rgb):
    r, g, b = (int(round(c)) for c in rgb[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def quant(arr, step=4):
    return (arr.astype(int) // step) * step + step // 2


def region_mode(img, x0, y0, x1, y1, inset=0.18):
    bw, bh = x1 - x0, y1 - y0
    ix, iy = int(bw * inset), int(bh * inset)
    sub = img[y0 + iy:y1 - iy, x0 + ix:x1 - ix]
    if sub.size == 0:
        sub = img[y0:y1, x0:x1]
    if sub.size == 0:
        return np.array([255, 255, 255], np.float32)
    q = quant(sub.reshape(-1, 3))
    vals, counts = np.unique(q, axis=0, return_counts=True)
    return vals[counts.argmax()].astype(np.float32)


def color_dist(a, b):
    return float(np.sqrt(((np.asarray(a, float) - np.asarray(b, float)) ** 2).sum()))


# logical widths (pt) of common phones/tablets/desktop — used to infer scale
_KNOWN_WIDTHS = [320, 360, 375, 390, 393, 402, 412, 414, 428, 430,
                 768, 820, 834, 1024, 1280, 1366, 1440, 1512, 1728, 1920]


def guess_scale(W, H, path=""):
    """Infer device pixel ratio from filename hints or known logical widths."""
    name = os.path.basename(path).lower()
    for s in (3, 2, 1):
        if f"@{s}x" in name or f"{s}x" in name:
            return float(s)
    for s in (3, 2, 1):
        lw = W / s
        if any(abs(lw - k) <= 2 for k in _KNOWN_WIDTHS):
            return float(s)
    return 3.0 if W >= 1000 else (2.0 if W >= 600 else 1.0)  # fallback by size


# ----------------------------------------------------------- background + mask
def detect_bg(img, border=0.04):
    h, w = img.shape[:2]
    bw = max(2, int(min(h, w) * border))
    ring = np.concatenate([
        img[:bw].reshape(-1, 3), img[-bw:].reshape(-1, 3),
        img[:, :bw].reshape(-1, 3), img[:, -bw:].reshape(-1, 3)])
    q = quant(ring)
    vals, counts = np.unique(q, axis=0, return_counts=True)
    return vals[counts.argmax()].astype(np.float32)


def fg_mask(img, bg, thresh=18.0):
    d = np.sqrt(((img.astype(np.float32) - bg) ** 2).sum(-1))
    return d > thresh


# ------------------------------------------------ connected components (numpy)
def label_components(mask):
    """4-connected labeling via iterative flood fill on a (downscaled) mask."""
    h, w = mask.shape
    labels = np.zeros((h, w), np.int32)
    cur = 0
    nbrs = ((-1, 0), (1, 0), (0, -1), (0, 1))
    for sy, sx in zip(*np.nonzero(mask)):
        if labels[sy, sx]:
            continue
        cur += 1
        stack = [(sy, sx)]
        labels[sy, sx] = cur
        while stack:
            cy, cx = stack.pop()
            for dy, dx in nbrs:
                ny, nx = cy + dy, cx + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not labels[ny, nx]:
                    labels[ny, nx] = cur
                    stack.append((ny, nx))
    return labels, cur


# ------------------------------------------------------- per-object measuring
_CORNER_K = 1.0 / (1.0 - 1.0 / math.sqrt(2))  # diagonal inset -> true radius (~3.41)


def measure_radius(submask):
    h, w = submask.shape
    for i in range(min(h, w) // 2):
        if submask[i, i]:
            return int(round(i * _CORNER_K))
    return 0


def detect_border(img, box, fill, bg):
    x0, y0, x1, y1 = box
    t = 2
    ring = np.concatenate([
        img[y0:y0 + t, x0:x1].reshape(-1, 3), img[y1 - t:y1, x0:x1].reshape(-1, 3),
        img[y0:y1, x0:x0 + t].reshape(-1, 3), img[y0:y1, x1 - t:x1].reshape(-1, 3)])
    if ring.size == 0:
        return None
    rc = quant(ring)
    vals, counts = np.unique(rc, axis=0, return_counts=True)
    rm = vals[counts.argmax()].astype(np.float32)
    return hexstr(rm) if (color_dist(rm, fill) > 24 and color_dist(rm, bg) > 24) else None


def detect_shadow(img, box, bg, pad=10):
    h = img.shape[0]
    x0, y0, x1, y1 = box
    by1 = min(h, y1 + pad)
    if by1 <= y1:
        return False
    band = img[y1:by1, x0:x1].astype(np.float32)
    return bool(band.size and (band.mean(-1) < bg.mean() - 6).mean() > 0.15)


def ink_color(img, x0, y0, x1, y1, bg):
    """Color of the ink/strokes in a box, measured against a KNOWN background
    (the container's fill). Robust even when bold text fills most of its bbox —
    we take the mode of pixels far from bg, not the bbox's dominant color."""
    sub = img[y0:y1, x0:x1].reshape(-1, 3).astype(np.float32)
    bg = np.asarray(bg, np.float32)
    if sub.size == 0:
        return bg
    far = sub[np.sqrt(((sub - bg) ** 2).sum(-1)) > 40]
    if far.shape[0] < 4:
        return bg
    fq = quant(far)
    fv, fc = np.unique(fq, axis=0, return_counts=True)
    return fv[fc.argmax()].astype(np.float32)


def classify(w, h, fill_density):
    if max(w, h) and abs(w - h) / max(w, h) < 0.18 and 0.55 < fill_density < 0.92:
        return "circle"
    if fill_density > 0.85:
        return "rounded_rect" if min(w, h) > 24 else "rect"
    if h < 70 and fill_density < 0.72:
        return "glyph"
    return "shape"


# ------------------------------------------------------------ recursive segment
def segment(img, region, local_bg, page_bg, P, depth):
    """Return measured child nodes inside `region`, recursing into containers.
    Coordinates in every returned node are ABSOLUTE (full-image) pixels."""
    rx0, ry0, rx1, ry1 = region
    sub = img[ry0:ry1, rx0:rx1]
    if sub.size == 0:
        return []
    mask = fg_mask(sub, local_bg, P["threshold"])
    H, W = mask.shape
    k = max(1, int(round(max(H, W) / P["label_edge"])))
    labels, n = label_components(mask[::k, ::k])

    nodes = []
    for lid in range(1, n + 1):
        ys, xs = np.nonzero(labels == lid)
        if ys.size == 0:
            continue
        x0 = rx0 + int(xs.min() * k); x1 = rx0 + int((xs.max() + 1) * k)
        y0 = ry0 + int(ys.min() * k); y1 = ry0 + int((ys.max() + 1) * k)
        x0, y0 = max(rx0, x0), max(ry0, y0)
        x1, y1 = min(rx1, x1), min(ry1, y1)
        w, h = x1 - x0, y1 - y0
        if w * h < P["min_area"]:
            continue
        if w >= (rx1 - rx0) * 0.97 and h >= (ry1 - ry0) * 0.97 and depth > 0:
            continue  # the region itself
        full = mask[y0 - ry0:y1 - ry0, x0 - rx0:x1 - rx0]
        dens = float(full.mean())
        kind = classify(w, h, dens)
        fill = region_mode(img, x0, y0, x1, y1)
        node = {"kind": kind, "bbox": [x0, y0, w, h], "fill_density": round(dens, 2),
                "fill": hexstr(fill),
                "color": hexstr(ink_color(img, x0, y0, x1, y1, local_bg))}
        if kind in ("rounded_rect", "rect", "circle"):
            if kind == "circle":
                node["radius"] = round(min(w, h) / 2, 1)
            else:
                r = measure_radius(full)
                if r > 1:
                    node["radius"] = r
            b = detect_border(img, (x0, y0, x1, y1), fill, page_bg)
            if b:
                node["border"] = b
            if depth == 0 and detect_shadow(img, (x0, y0, x1, y1), page_bg):
                node["shadow"] = True
            if depth < P["max_depth"] and min(w, h) > 28 and dens > 0.8:
                kids = segment(img, (x0, y0, x1, y1), fill, page_bg, P, depth + 1)
                if kids:
                    node["children"] = kids
        nodes.append(node)
    return group_text(nodes, P["cap_max"])


def group_text(nodes, cap_max, gap_k=2.3):
    """Consolidate fragments into clean nodes:
    - small non-container components on a shared horizontal row -> one text line
      (split only where the x-gap is large, e.g. between separate labels);
    - a lone ~square small blob -> an icon;
    - everything large (cards, pills, chips, bars) -> kept as the measured shape.
    Robust to letters segmenting inconsistently (some as 'circle', some 'glyph')."""
    cand = [m for m in nodes
            if m["bbox"][3] <= cap_max and m["fill_density"] < 0.97
            and "children" not in m]
    big = [m for m in nodes if m not in cand]

    # cluster candidates into rows by vertical-center proximity
    cand.sort(key=lambda m: m["bbox"][1] + m["bbox"][3] / 2)
    rows, used = [], set()
    for i, a in enumerate(cand):
        if i in used:
            continue
        ac, ah = a["bbox"][1] + a["bbox"][3] / 2, a["bbox"][3]
        row = [a]; used.add(i)
        for j, b in enumerate(cand):
            if j in used:
                continue
            bc, bh = b["bbox"][1] + b["bbox"][3] / 2, b["bbox"][3]
            if abs(bc - ac) < max(ah, bh) * 0.55:
                row.append(b); used.add(j)
        rows.append(row)

    def flush(seg):
        x0 = min(m["bbox"][0] for m in seg); y0 = min(m["bbox"][1] for m in seg)
        x1 = max(m["bbox"][0] + m["bbox"][2] for m in seg)
        y1 = max(m["bbox"][1] + m["bbox"][3] for m in seg)
        caps = sorted(m["bbox"][3] for m in seg); cap = caps[len(caps) // 2]
        aspect = (x1 - x0) / max(y1 - y0, 1)
        is_text = len(seg) >= 2 or aspect > 2.2
        if not is_text:
            return {"kind": "icon", "bbox": [x0, y0, x1 - x0, y1 - y0],
                    "fill": seg[0].get("fill")}
        col = Counter(m.get("color", "#000000") for m in seg).most_common(1)[0][0]
        return {"kind": "text", "bbox": [x0, y0, x1 - x0, y1 - y0],
                "cap_h": cap, "font_px": int(round(cap / 0.7)), "color": col}

    out = []
    for row in rows:
        row.sort(key=lambda m: m["bbox"][0])
        caps = sorted(m["bbox"][3] for m in row); cap = caps[len(caps) // 2]
        seg = [row[0]]
        for nxt in row[1:]:
            prev = seg[-1]
            gap = nxt["bbox"][0] - (prev["bbox"][0] + prev["bbox"][2])
            if gap > cap * gap_k:
                out.append(flush(seg)); seg = [nxt]
            else:
                seg.append(nxt)
        out.append(flush(seg))

    cleaned = []
    for m in big:
        bw, bh = m["bbox"][2], m["bbox"][3]
        if "children" not in m and min(bw, bh) < 9:
            continue  # sub-letter stroke / hairline fragment -> noise
        if "children" not in m and m["kind"] not in ("rounded_rect", "rect", "circle"):
            m["kind"] = "icon"
        cleaned.append(m)
    return merge_icons(sorted(out + cleaned, key=lambda m: (m["bbox"][1], m["bbox"][0])),
                       cap_max)


def merge_icons(nodes, cap_max):
    """Fold clustered icon + small-shape fragments into single icon nodes (a
    multi-part glyph like a gift/flag/chevron splits into several components).
    Text and real containers (with children) are never absorbed."""
    def is_frag(m):
        return m["kind"] == "icon" or (
            "children" not in m and m["kind"] in ("rect", "rounded_rect", "circle")
            and min(m["bbox"][2], m["bbox"][3]) < cap_max)

    frags = [m for m in nodes if is_frag(m)]
    rest = [m for m in nodes if not is_frag(m)]
    frags.sort(key=lambda m: m["bbox"][2] * m["bbox"][3], reverse=True)
    used, out = set(), []
    for i, a in enumerate(frags):
        if i in used:
            continue
        ax0, ay0, aw, ah = a["bbox"]; ax1, ay1 = ax0 + aw, ay0 + ah
        group = [a]; used.add(i); changed = True
        while changed:
            changed = False
            for j, b in enumerate(frags):
                if j in used:
                    continue
                bx0, by0, bw, bh = b["bbox"]; bx1, by1 = bx0 + bw, by0 + bh
                gap = max(8, 0.6 * min(aw, ah, bw, bh))
                if not (bx0 > ax1 + gap or bx1 < ax0 - gap or
                        by0 > ay1 + gap or by1 < ay0 - gap):
                    group.append(b); used.add(j)
                    ax0, ay0 = min(ax0, bx0), min(ay0, by0)
                    ax1, ay1 = max(ax1, bx1), max(ay1, by1)
                    changed = True
        if len(group) == 1 and group[0]["kind"] != "icon":
            out.append(group[0])  # a lone real shape stays a shape
        else:
            out.append({"kind": "icon", "bbox": [ax0, ay0, ax1 - ax0, ay1 - ay0],
                        "fill": a.get("fill")})
    return sorted(rest + out, key=lambda m: (m["bbox"][1], m["bbox"][0]))


# ----------------------------------------------- sub-threshold border detection
def _iou(a, b):
    ax, ay, aw, ah = a; bx, by, bw, bh = b
    ix0, iy0 = max(ax, bx), max(ay, by)
    ix1, iy1 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    iw, ih = max(0, ix1 - ix0), max(0, iy1 - iy0)
    inter = iw * ih
    return inter / (aw * ah + bw * bh - inter + 1e-9)


def _runs(idx, gap):
    """Contiguous runs over sorted indices, bridging gaps <= `gap` px."""
    if idx.size == 0:
        return []
    out = []; s = p = int(idx[0])
    for v in idx[1:]:
        v = int(v)
        if v - p > gap:
            out.append((s, p)); s = v
        p = v
    out.append((s, p))
    return out


def _line_segments(line, min_len, min_cov, solid_gap=6, dash_gap=12):
    """Split one row/column of edge pixels into the STRAIGHT SIDES it contains.
    Unlike a first..last extent, this resolves several boxes that share a column
    (a left-aligned stack of card/chip/input) into one segment per box. First
    bridge anti-alias gaps (`solid_gap`), then merge across dash gaps (`dash_gap`)
    only while coverage stays high, so dashes stay one side but a real inter-box
    gap splits. Each emitted side must be long and dense enough (rejects the
    scattered edges of text)."""
    raw = _runs(np.flatnonzero(line), solid_gap)
    if not raw:
        return []
    groups = [[raw[0]]]
    for r in raw[1:]:
        cur = groups[-1]
        span = r[1] - cur[0][0] + 1
        covered = sum(b - a + 1 for a, b in cur) + (r[1] - r[0] + 1)
        if r[0] - cur[-1][1] <= dash_gap and covered / span >= min_cov:
            cur.append(r)
        else:
            groups.append([r])
    out = []
    for grp in groups:
        a, b = grp[0][0], grp[-1][1]; span = b - a + 1
        covered = sum(e - s + 1 for s, e in grp)
        if span >= min_len and covered / span >= min_cov:
            out.append((a, b))
    return out


def _edge_color(img, x0, y0, x1, y1, fill):
    """Color of the border line itself: the frequent-enough color in a thin strip
    over the top edge that is FARTHEST from the interior fill (the 1px border is a
    minority of the strip, so a plain mode just returns the fill/bg)."""
    strip = img[max(0, y0 - 1):y0 + 2, x0:x1].reshape(-1, 3).astype(np.float32)
    if strip.size == 0:
        return np.asarray(fill, np.float32)
    q = quant(strip); v, c = np.unique(q, axis=0, return_counts=True)
    keep = v[c >= max(3, 0.08 * c.sum())]
    if keep.shape[0] == 0:
        keep = v
    d = np.sqrt(((keep - np.asarray(fill, np.float32)) ** 2).sum(-1))
    return keep[d.argmax()].astype(np.float32)


def detect_border_rects(img, page_bg, P):
    """Find axis-aligned rectangles drawn with faint borders (below the fg/bg
    threshold) — cards, dashed empty-states, input outlines. Returns container
    nodes the connected-component pass can't see because their fill ~= the bg."""
    g = img.mean(2).astype(np.float32)
    H, W = g.shape
    t = P["border_threshold"]
    ev = np.abs(np.diff(g, axis=1)) > t          # vertical edges  (H × W-1)
    eh = np.abs(np.diff(g, axis=0)) > t          # horizontal edges (H-1 × W)
    # min side length to count an edge run as a box side. Verticals are kept
    # short (input fields are low, and rounded corners eat into the straight
    # run) — the 4-paired-sides + coverage tests below reject text/icon noise.
    minV = max(20, int(0.015 * H)); minH = max(24, int(0.03 * W)); cov = 0.30

    Vsegs = []
    for x in np.flatnonzero(ev.sum(0) > minV):
        for a, b in _line_segments(ev[:, x], minV, cov):
            Vsegs.append((int(x), a, b))
    Hsegs = []
    for y in np.flatnonzero(eh.sum(1) > minH):
        for a, b in _line_segments(eh[y, :], minH, cov):
            Hsegs.append((int(y), a, b))

    def cluster(segs):                            # merge collinear sides (within
        out = []                                  # 4px) ONLY when their extents
        for c, a, b in sorted(segs):              # also overlap, so a stack of
            hit = None                            # same-x boxes stays separate
            for i, (pc, pa, pb) in enumerate(out):
                if abs(c - pc) <= 4 and a <= pb + 6 and b >= pa - 6:
                    hit = i; break
            if hit is None:
                out.append((c, a, b))
            else:
                pc, pa, pb = out[hit]
                out[hit] = (pc, min(pa, a), max(pb, b))
        return out
    Vsegs, Hsegs = cluster(Vsegs), cluster(Hsegs)

    minbox = max(40, int(0.04 * min(W, H)))       # min width of a recoverable box
    minh = max(28, int(0.02 * min(W, H)))          # min height — input fields are
    rtol = max(8, int(0.03 * W))                   # wide but short, so gate height
                                                   # separately and more leniently;
                                                   # 4 paired faint sides already
                                                   # reject text/divider noise.
    # corners inset the H-borders by the radius, so rtol stays generous

    def find_v(xt, y0, y1):        # nearest vertical line near xt that ~equals [y0,y1]
        # slack = the corner inset (a rounded box's vertical side stops ~radius
        # short of the true top/bottom). Keep it a small ABSOLUTE allowance, not
        # a fraction of height — otherwise a short side can validate the WRONG
        # bottom edge of the next box in a tight stack and forge an over-tall box.
        sl = min(0.30 * (y1 - y0), max(8, int(0.012 * H))) + 2
        best = None                 # must cover the box AND not run far past it
                                    # (else a tall divider forges partial sub-boxes)
        for x, a, b in Vsegs:
            if (abs(x - xt) <= rtol and a <= y0 + sl and b >= y1 - sl
                    and a >= y0 - sl and b <= y1 + sl):
                if best is None or abs(x - xt) < abs(best - xt):
                    best = x
        return best

    rects = []
    for yt, ax0, ax1 in Hsegs:                    # pair a top border with a bottom
        for yb, bx0, bx1 in Hsegs:
            if yb - yt < minh or abs(ax0 - bx0) > rtol or abs(ax1 - bx1) > rtol:
                continue
            hx0, hx1 = min(ax0, bx0), max(ax1, bx1)
            if hx1 - hx0 < minbox:
                continue
            xl, xr = find_v(hx0, yt, yb), find_v(hx1, yt, yb)   # true edges from verticals
            if xl is None or xr is None or xr - xl < minbox:
                continue
            if xr - xl > 0.97 * W and yb - yt > 0.97 * H:       # skip whole-page box
                continue
            rects.append([xl, yt, xr - xl, yb - yt])

    rects.sort(key=lambda r: r[2] * r[3], reverse=True)
    keep = []
    for r in rects:
        if not any(_iou(r, k) > 0.8 for k in keep):
            keep.append(r)

    nodes = []
    for x, y, w, h in keep:
        fill = region_mode(img, x, y, x + w, y + h)
        b = detect_border(img, (x, y, x + w, y + h), fill, page_bg) \
            or hexstr(_edge_color(img, x, y, x + w, y + h, fill))
        # radius: diagonal walk on the edge map; arc-inset -> true radius
        r = 0
        for i in range(1, max(2, min(60, w // 2, h // 2))):
            if (y + i < eh.shape[0] and x + i < eh.shape[1] and eh[y + i, x + i]) or \
               (y + i < ev.shape[0] and x + i < ev.shape[1] and ev[y + i, x + i]):
                r = int(round(i * _CORNER_K)); break
        node = {"kind": "rounded_rect", "bbox": [x, y, w, h], "fill_density": 0.5,
                "fill": hexstr(fill), "border": b, "from_border_scan": True}
        if r > 1:
            node["radius"] = r
        nodes.append(node)
    return nodes


def _node_area(n):
    return n["bbox"][2] * n["bbox"][3]


def _contains(a, b, tol=4):
    ax, ay, aw, ah = a["bbox"]; bx, by, bw, bh = b["bbox"]
    return (ax - tol <= bx and ay - tol <= by and ax + aw + tol >= bx + bw
            and ay + ah + tol >= by + bh and _node_area(a) > _node_area(b))


def insert_container(roots, rect):
    """Nest a new border-rect into the tree by containment: attach it under the
    smallest existing node that contains it, and pull that parent's children
    that fall inside the rect into the rect."""
    best = None
    for n in _walk(roots):
        if _contains(n, rect) and (best is None or _node_area(n) < _node_area(best)):
            best = n
    if best is not None:
        best.setdefault("children", [])
        siblings = best["children"]
    else:
        siblings = roots
    rect["children"] = []
    keep = []
    for c in siblings:
        (rect["children"] if _contains(rect, c) else keep).append(c)
    keep.append(rect)
    siblings[:] = keep


# --------------------------------------------- faint / low-contrast line recovery
def _hex2rgb(h):
    if not h or not h.startswith("#") or len(h) < 7:
        return None
    return (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))


def _ink_cols(img, x0, x1, y0, y1, bg, thr):
    """Boolean per-column: does this column hold any ink (distance from bg > thr)
    within the row band [y0,y1)?  Used to re-find faint text the CC pass dropped."""
    sub = img[max(0, y0):y1, max(0, x0):x1].astype(np.float32)
    if sub.size == 0:
        return np.zeros(0, bool)
    d = np.sqrt(((sub - np.asarray(bg, np.float32)) ** 2).sum(-1))
    return (d > thr).any(0)


def consolidate_faint_lines(img, nodes, bx0, bx1, bg, P):
    """Repair text that the connected-component pass fragmented because thin,
    low-contrast glyphs fell below min_area (e.g. a long grey sentence centered in
    a white card). For each row of >=2 text fragments, re-scan the row band at a
    LOWER threshold and rebuild the line at its TRUE ink extent (word-gap tolerant,
    so a real gap between separate labels still splits). Recovering the full extent
    is what lets alignment read 'center' instead of a fragment's offset position."""
    txt = [n for n in nodes if n.get("kind") == "text"]
    if len(txt) >= 2:
        lo = max(6, int(P["threshold"] * 0.45))
        txt.sort(key=lambda m: m["bbox"][1] + m["bbox"][3] / 2)
        used, rows = set(), []
        for i, a in enumerate(txt):
            if i in used:
                continue
            ac, ah = a["bbox"][1] + a["bbox"][3] / 2, a["bbox"][3]
            row = [a]; used.add(i)
            for j, b in enumerate(txt):
                if j in used:
                    continue
                bc, bh = b["bbox"][1] + b["bbox"][3] / 2, b["bbox"][3]
                if abs(bc - ac) < max(ah, bh) * 0.55:
                    row.append(b); used.add(j)
            rows.append(row)
        for row in rows:
            if len(row) < 2:
                continue
            row.sort(key=lambda m: m["bbox"][0])
            y0 = min(m["bbox"][1] for m in row)
            y1 = max(m["bbox"][1] + m["bbox"][3] for m in row)
            cap = sorted(m["bbox"][3] for m in row)[len(row) // 2]
            gap = max(16, int(1.6 * cap))     # bridge spaces/em-dashes, not columns
            cols = _ink_cols(img, bx0, bx1, y0, y1, bg, lo)
            if not cols.size:
                continue
            idx = np.flatnonzero(cols) + max(0, bx0)
            newlines = []
            for a, b in _runs(idx, gap):
                if b - a < cap:
                    continue
                members = [m for m in row
                           if not (m["bbox"][0] > b or m["bbox"][0] + m["bbox"][2] < a)]
                if not members:
                    continue
                col = Counter(m.get("color", "#000000") for m in members).most_common(1)[0][0]
                newlines.append({"kind": "text", "bbox": [a, y0, b - a + 1, y1 - y0],
                                 "cap_h": cap, "font_px": int(round(cap / 0.7)),
                                 "color": col})
            # only adopt when the rebuild actually widened/merged (don't churn
            # already-correct rows that re-derive to the same boxes)
            old_span = sum(m["bbox"][2] for m in row)
            new_span = sum(n["bbox"][2] for n in newlines)
            if newlines and (len(newlines) < len(row) or new_span > old_span * 1.15):
                for m in row:
                    if m in nodes:
                        nodes.remove(m)
                nodes.extend(newlines)
    for n in nodes:
        if n.get("children"):
            x, y, w, h = n["bbox"]
            consolidate_faint_lines(img, n["children"], x, x + w,
                                    _hex2rgb(n.get("fill")) or bg, P)


# ------------------------------------------------------- text alignment within parent
def _h_align(cb, pb):
    """Horizontal alignment of a text box within its container, from the margins.
    Robust to a slightly under-detected text bbox: balanced substantial margins
    read as 'center', a small margin on one side as that side."""
    cx0, _, cw, _ = cb; px0, _, pw, _ = pb
    lm = cx0 - px0; rm = (px0 + pw) - (cx0 + cw)
    if lm < 0 or rm < 0 or pw <= 0:
        return "left"
    near = 0.12 * pw
    if lm <= near and rm <= near:
        return "center"
    if lm <= near:
        return "left"
    if rm <= near:
        return "right"
    return "center" if abs(lm - rm) <= 0.30 * pw else ("left" if lm < rm else "right")


def infer_alignment(nodes, parent_bbox, top=False):
    # Alignment is only meaningful WITHIN a real container. A top-level text node
    # has no box to center in — its measured x IS its position — so aligning it
    # against the whole page wrongly centers/right-justifies left-aligned lines
    # (e.g. a heading/subtitle offset from a sidebar). Force such nodes to left.
    for n in nodes:
        if n["kind"] == "text":
            n["align"] = "left" if top else _h_align(n["bbox"], parent_bbox)
        if n.get("children"):
            infer_alignment(n["children"], n["bbox"])


# --------------------------------------------------------------- spec assembly
def to_pt(node, scale):
    x, y, w, h = node["bbox"]
    node["bbox_pt"] = [round(x / scale, 1), round(y / scale, 1),
                       round(w / scale, 1), round(h / scale, 1)]
    if "radius" in node:
        node["radius_pt"] = round(node["radius"] / scale, 1)
    if "font_px" in node:
        node["font_pt"] = round(node["font_px"] / scale, 1)
    if "cap_h" in node:
        node["cap_pt"] = round(node["cap_h"] / scale, 1)
    for c in node.get("children", []):
        to_pt(c, scale)
    return node


def assign_ids(nodes, ctr=[0]):
    for n in nodes:
        ctr[0] += 1
        n["id"] = ctr[0]
        assign_ids(n.get("children", []), ctr)
    return nodes


def cmd_spec(args):
    img = load_rgb(args.image)
    H, W = img.shape[:2]
    scale = args.scale if args.scale > 0 else guess_scale(W, H, args.image)
    if args.scale <= 0:
        print(f"  auto-scale: {scale:g} (from {W}x{H}px -> "
              f"{W / scale:g}pt wide)", file=sys.stderr)
    bg = detect_bg(img)
    cap_max = args.cap_max if args.cap_max > 0 else max(int(0.04 * H), 40)
    P = {"threshold": args.threshold, "min_area": args.min_area,
         "label_edge": args.label_edge, "max_depth": args.max_depth,
         "cap_max": cap_max, "border_threshold": args.border_threshold}
    tree = segment(img, (0, 0, W, H), bg, bg, P, 0)

    border_added = 0
    if not args.no_borders:
        existing = list(_walk(tree))
        new = []
        for r in detect_border_rects(img, bg, P):
            if any(_iou(r["bbox"], e["bbox"]) > 0.55 for e in existing):
                continue
            if any(_iou(r["bbox"], n["bbox"]) > 0.7 for n in new):
                continue
            new.append(r)
        new.sort(key=_node_area, reverse=True)
        for r in new:
            insert_container(tree, r)
        border_added = len(new)

    consolidate_faint_lines(img, tree, 0, W, bg, P)
    infer_alignment(tree, [0, 0, W, H], top=True)
    for n in tree:
        to_pt(n, scale)
    assign_ids(tree)

    q = quant(img.reshape(-1, 3), 8)
    vals, counts = np.unique(q, axis=0, return_counts=True)
    order = counts.argsort()[::-1][:8]
    palette = [{"hex": hexstr(vals[i]), "pct": round(100 * counts[i] / counts.sum(), 1)}
               for i in order]

    def count(ns):
        c = len(ns)
        for n in ns:
            c += count(n.get("children", []))
        return c

    spec = {
        "image": args.image, "size_px": [W, H], "scale": scale,
        "size_pt": [round(W / scale, 1), round(H / scale, 1)],
        "background": hexstr(bg), "palette": palette,
        "object_count": count(tree), "tree": tree,
        "notes": [
            "Coordinates are absolute. bbox_pt = bbox_px / scale (logical points).",
            "Tree is nested: a container's `children` are measured inside it.",
            "Colors are region-mode / stroke-mode (anti-alias robust).",
            "Font family is NOT measurable from pixels — resolve by context "
            "(iOS=>SF Pro). font_pt/cap_pt and color ARE measured.",
            "Text is not OCR'd — read the chars from `tile` output.",
        ],
    }
    out = args.out or (os.path.splitext(args.image)[0] + ".spec.json")
    with open(out, "w") as f:
        json.dump(spec, f, indent=2)
    print(f"spec -> {out}")
    print(f"  bg {spec['background']}  {W}x{H}px (scale {scale:g} -> "
          f"{spec['size_pt'][0]}x{spec['size_pt'][1]}pt)")
    print(f"  {len(tree)} top-level objects, {spec['object_count']} total (nested)")
    if border_added:
        print(f"  + {border_added} faint-bordered container(s) recovered by border scan")


# ------------------------------------------------------------------- annotate
def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))


def cmd_annotate(args):
    spec = json.load(open(args.spec))
    im = Image.open(spec["image"]).convert("RGB")
    d = ImageDraw.Draw(im, "RGBA")
    colors = {0: (255, 0, 0, 255), 1: (0, 150, 255, 255), 2: (0, 200, 0, 255)}

    def draw(nodes, depth=0):
        for n in nodes:
            x, y, w, h = n["bbox"]
            col = colors.get(depth, (255, 0, 255, 255))
            d.rectangle([x, y, x + w, y + h], outline=col, width=2)
            tag = f"{n['id']}:{n['kind']}"
            d.rectangle([x, y - 14, x + 8 * len(tag), y], fill=(0, 0, 0, 160))
            d.text((x + 1, y - 13), tag, fill=(255, 255, 255, 255))
            draw(n.get("children", []), depth + 1)

    draw(spec["tree"])
    out = args.out or (os.path.splitext(args.spec)[0] + ".annotated.png")
    im.save(out)
    print(f"annotated overlay -> {out}  ({spec['object_count']} boxes)")


# ------------------------------------------------------------------- scaffold
def cmd_scaffold(args):
    spec = json.load(open(args.spec))
    W, H = spec["size_pt"]
    lines = []

    def emit(nodes, parent):
        # children are positioned RELATIVE to their container (CSS absolute is
        # relative to the nearest positioned ancestor, which is the parent div)
        pox, poy, pw, _ = parent["bbox_pt"] if parent else (0, 0, W, H)
        for n in nodes:
            x, y, w, h = n["bbox_pt"]
            rx, ry = round(x - pox, 1), round(y - poy, 1)
            if n["kind"] == "text":
                al = n.get("align", "left")
                st = ["position:absolute", f"top:{ry}px",
                      f"font-size:{n.get('font_pt', 12)}px",
                      f"color:{n.get('color', '#000')}", "line-height:1.2"]
                if al == "center":
                    st += ["left:0", "right:0", "text-align:center"]
                elif al == "right":
                    st += ["left:0", f"right:{round(pw - (rx + w), 1)}px",
                           "text-align:right"]
                else:
                    st += [f"left:{rx}px", "white-space:nowrap"]
                lines.append(f'<div data-id="{n["id"]}" data-kind="text" '
                             f'data-align="{al}" style="{";".join(st)}">'
                             f'{{{{text:{n["id"]}}}}}</div>')
                continue
            st = ["position:absolute", f"left:{rx}px", f"top:{ry}px",
                  f"width:{w}px", f"height:{h}px", "box-sizing:border-box"]
            if n["kind"] in ("icon", "glyph", "shape"):
                if n["kind"] != "icon":
                    st.append(f"background:{n.get('fill', 'transparent')}")
                lines.append(f'<div data-id="{n["id"]}" data-kind="{n["kind"]}" '
                             f'style="{";".join(st)}"><!--{{{{icon:{n["id"]}}}}}--></div>')
            else:  # container shape
                if "fill" in n:
                    st.append(f"background:{n['fill']}")
                if "radius_pt" in n:
                    st.append(f"border-radius:{n['radius_pt']}px")
                elif n["kind"] == "circle":
                    st.append("border-radius:50%")
                if "border" in n:
                    st.append(f"border:1px solid {n['border']}")
                if n.get("shadow") or n.get("from_border_scan"):
                    st.append("box-shadow:0 1px 3px rgba(20,20,15,0.06)")
                lines.append(f'<div data-id="{n["id"]}" data-kind="{n["kind"]}" '
                             f'style="{";".join(st)}">')
                emit(n.get("children", []), n)
                lines.append("</div>")

    emit(spec["tree"], None)
    body = "\n".join(lines)
    html = f"""<!doctype html><html><head><meta charset="utf-8">
<style>
* {{ margin:0; box-sizing:border-box; }}
body {{ font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text',Inter,sans-serif; }}
#screen {{ position:relative; width:{W}px; height:{H}px;
           background:{spec['background']}; overflow:hidden; }}
</style></head><body>
<!-- shotspec scaffold: every box is at its MEASURED position/size.
     Replace {{{{text:N}}}} with the real copy (from tiles) and
     {{{{icon:N}}}} comments with inline SVG sized to the box.
     Do NOT move/resize boxes — geometry is measured ground truth. -->
<div id="screen">
{body}
</div></body></html>"""
    out = args.out or (os.path.splitext(args.spec)[0] + ".scaffold.html")
    with open(out, "w") as f:
        f.write(html)
    print(f"scaffold -> {out}  (viewport {W}x{H}pt; fill text + icon placeholders)")


# ----------------------------------------------------------------------- diff
def cmd_diff(args):
    a = Image.open(args.original).convert("RGB")
    b = Image.open(args.render).convert("RGB")
    if b.size != a.size:
        print(f"  resizing render {b.size} -> {a.size}", file=sys.stderr)
        b = b.resize(a.size)
    A = np.asarray(a).astype(np.float32); B = np.asarray(b).astype(np.float32)
    diff = np.sqrt(((A - B) ** 2).sum(-1))
    norm = diff / (255 * math.sqrt(3))
    print(f"diff score: {norm.mean() * 100:.2f}/100  (0 = identical; lower is closer)")
    if args.out:
        heat = np.zeros_like(A); heat[..., 0] = np.clip(diff, 0, 255)
        Image.fromarray((A * 0.4 + heat * 0.6).astype(np.uint8)).save(args.out)
        print(f"  heatmap -> {args.out}")
    g = args.grid; Hh, Ww = norm.shape; cells = []
    for r in range(g):
        for c in range(g):
            y0, y1 = int(r * Hh / g), int((r + 1) * Hh / g)
            x0, x1 = int(c * Ww / g), int((c + 1) * Ww / g)
            cells.append((float(norm[y0:y1, x0:x1].mean() * 100), x0, y0, x1, y1))
    cells.sort(reverse=True)
    print(f"  worst {min(args.top, len(cells))} regions (orig px):")
    for sc, x0, y0, x1, y1 in cells[:args.top]:
        print(f"    {sc:5.1f}  x[{x0}..{x1}] y[{y0}..{y1}]")


def cmd_color(args):
    img = load_rgb(args.image); r = args.radius
    for i in range(0, len(args.points), 2):
        x, y = args.points[i], args.points[i + 1]
        m = region_mode(img, max(0, x - r), max(0, y - r), x + r, y + r, inset=0)
        print(f"  ({x},{y}) r{r}: {hexstr(m)}")


def cmd_tile(args):
    im = Image.open(args.image).convert("RGB"); W, H = im.size
    me = args.max_edge
    cols = max(1, math.ceil(W / me)); rows = max(1, math.ceil(H / me)); ov = args.overlap
    outdir = args.out or (os.path.splitext(args.image)[0] + "_tiles")
    os.makedirs(outdir, exist_ok=True)
    tw, th = W / cols, H / rows; tiles = []
    for r in range(rows):
        for c in range(cols):
            x0 = max(0, int(c * tw - tw * ov)); y0 = max(0, int(r * th - th * ov))
            x1 = min(W, int((c + 1) * tw + tw * ov)); y1 = min(H, int((r + 1) * th + th * ov))
            name = f"tile_r{r}_c{c}.png"
            im.crop((x0, y0, x1, y1)).save(os.path.join(outdir, name))
            tiles.append({"file": name, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    json.dump({"image": args.image, "width": W, "height": H, "tiles": tiles},
              open(os.path.join(outdir, "tiles.json"), "w"), indent=2)
    print(f"{len(tiles)} tile(s) ({rows}x{cols}) -> {outdir}/ (each <= {me}px)")
    for t in tiles:
        print(f"  {t['file']}: x[{t['x0']}..{t['x1']}] y[{t['y0']}..{t['y1']}]")


# ------------------------------------------------------------------------ main
def main():
    p = argparse.ArgumentParser(prog="shotspec", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("tile"); t.add_argument("image"); t.add_argument("--out")
    t.add_argument("--max-edge", type=int, default=1400)
    t.add_argument("--overlap", type=float, default=0.12); t.set_defaults(func=cmd_tile)

    s = sub.add_parser("spec"); s.add_argument("image"); s.add_argument("--out")
    s.add_argument("--scale", type=float, default=0.0,
                   help="device pixel ratio; 0 = auto-detect from size/filename")
    s.add_argument("--threshold", type=float, default=18.0)
    s.add_argument("--min-area", type=int, default=120)
    s.add_argument("--label-edge", type=int, default=1500)
    s.add_argument("--cap-max", type=int, default=0,
                   help="max text cap-height px (0=auto, 0.04*height)")
    s.add_argument("--max-depth", type=int, default=2)
    s.add_argument("--border-threshold", type=float, default=4.0,
                   help="grayscale-gradient threshold for faint border detection")
    s.add_argument("--no-borders", action="store_true",
                   help="disable sub-threshold border/container detection")
    s.set_defaults(func=cmd_spec)

    a = sub.add_parser("annotate"); a.add_argument("spec"); a.add_argument("--out")
    a.set_defaults(func=cmd_annotate)

    sc = sub.add_parser("scaffold"); sc.add_argument("spec"); sc.add_argument("--out")
    sc.set_defaults(func=cmd_scaffold)

    d = sub.add_parser("diff"); d.add_argument("original"); d.add_argument("render")
    d.add_argument("--out"); d.add_argument("--grid", type=int, default=12)
    d.add_argument("--top", type=int, default=8); d.set_defaults(func=cmd_diff)

    c = sub.add_parser("color"); c.add_argument("image")
    c.add_argument("points", type=int, nargs="+"); c.add_argument("--radius", type=int, default=6)
    c.set_defaults(func=cmd_color)

    args = p.parse_args(); args.func(args)


if __name__ == "__main__":
    main()
