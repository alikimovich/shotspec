#!/usr/bin/env python3
"""shotspec self-test: synthesize images with KNOWN ground truth, run the CLI,
and assert the measurements come back within tolerance. Run: python3 tests/selftest.py"""
import json, os, subprocess, sys, tempfile
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(HERE, "..", "shotspec.py")
SAMPLES = os.path.join(HERE, "samples")
os.makedirs(SAMPLES, exist_ok=True)
sys.path.insert(0, os.path.join(HERE, ".."))
import shotspec  # noqa: E402  (unit-test the pure functions too)

PASS, FAIL = 0, 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1; print(f"  ok   {name}")
    else:
        FAIL += 1; print(f"  FAIL {name}  {detail}")


def run(*args):
    return subprocess.run([sys.executable, CLI, *args],
                          capture_output=True, text=True)


def flatten(nodes):
    for n in nodes:
        yield n
        yield from flatten(n.get("children", []))


def near(node, cx, cy, tol=12):
    x, y, w, h = node["bbox"]
    return abs(x + w / 2 - cx) <= tol and abs(y + h / 2 - cy) <= tol


# ---- build a sample with known elements ------------------------------------
def _font(size):
    from PIL import ImageFont
    for fp in ("/System/Library/Fonts/Supplemental/Arial.ttf",
               "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(fp):
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


def make_sample():
    img = Image.new("RGB", (800, 600), (250, 249, 246))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([50, 80, 449, 319], radius=24, fill=(212, 223, 246))   # card
    d.ellipse([80, 410, 159, 489], fill=(226, 222, 218))                        # circle r40 c(120,450)
    d.rounded_rectangle([550, 400, 719, 469], radius=12, fill=(20, 20, 15))     # button
    d.text((100, 150), "ACCOUNT", fill=(38, 38, 34), font=_font(34))            # text on card
    # faint-bordered box: interior == bg (CC misses it), border just below the
    # fg/bg threshold (border-scan should recover it)
    d.rectangle([200, 500, 700, 560], outline=(242, 241, 236), width=2)
    # a LEFT-ALIGNED STACK of faint boxes sharing the same x-column as the box
    # above — the case that defeats a first..last vertical extent (the column
    # spans all three boxes). One is deliberately SHORT (40px) to exercise the
    # short-side thresholds. All three must come back as separate containers.
    d.rectangle([200, 360, 500, 400], outline=(242, 241, 236), width=2)  # 300x40
    d.rectangle([200, 420, 500, 470], outline=(242, 241, 236), width=2)  # 300x50
    p = os.path.join(SAMPLES, "sample1.png")
    img.save(p)
    return p


# ---- unit tests on pure functions ------------------------------------------
print("unit: guess_scale")
check("1206px -> 3", shotspec.guess_scale(1206, 2622) == 3.0)
check("1170px -> 3", shotspec.guess_scale(1170, 2532) == 3.0)
check("750px  -> 2", shotspec.guess_scale(750, 1334) == 2.0)
check("390px  -> 1", shotspec.guess_scale(390, 844) == 1.0)
check("@2x filename", shotspec.guess_scale(900, 600, "foo@2x.png") == 2.0)

print("unit: color helpers")
img = shotspec.load_rgb(make_sample())
bg = shotspec.detect_bg(img)
check("detect_bg ~ #FAF9F6", shotspec.color_dist(bg, (250, 249, 246)) < 8,
      f"got {shotspec.hexstr(bg)}")
cm = shotspec.region_mode(img, 60, 90, 200, 200)
check("region_mode card fill", shotspec.color_dist(cm, (212, 223, 246)) < 10,
      f"got {shotspec.hexstr(cm)}")

# ---- integration: spec / annotate / scaffold / diff ------------------------
print("integration: spec")
sample = os.path.join(SAMPLES, "sample1.png")
spec_path = os.path.join(SAMPLES, "sample1.spec.json")
r = run("spec", sample, "--scale", "1", "--out", spec_path)
check("spec exits 0", r.returncode == 0, r.stderr.strip())
spec = json.load(open(spec_path))
check("bg hex", spec["background"] == "#FAFAF6" or
      shotspec.color_dist([int(spec["background"][i:i+2], 16) for i in (1, 3, 5)],
                          (250, 249, 246)) < 8, spec["background"])
nodes = list(flatten(spec["tree"]))

card = [n for n in nodes if near(n, 250, 200, 20) and n["kind"] in ("rounded_rect", "rect")]
check("card detected", len(card) >= 1)
if card:
    c = max(card, key=lambda n: n["bbox"][2] * n["bbox"][3])
    check("card width ~400", abs(c["bbox"][2] - 400) <= 12, f"got {c['bbox'][2]}")
    check("card height ~240", abs(c["bbox"][3] - 240) <= 12, f"got {c['bbox'][3]}")
    check("card radius ~24", abs(c.get("radius", 0) - 24) <= 12, f"got {c.get('radius')}")
    check("card fill", shotspec.color_dist(
        [int(c["fill"][i:i+2], 16) for i in (1, 3, 5)], (212, 223, 246)) < 12, c["fill"])

circ = [n for n in nodes if n["kind"] == "circle" and near(n, 120, 450, 16)]
check("circle detected", len(circ) >= 1)
if circ:
    check("circle radius ~40", abs(circ[0].get("radius", 0) - 40) <= 8,
          f"got {circ[0].get('radius')}")

btn = [n for n in nodes if near(n, 635, 435, 20)]
check("button detected", len(btn) >= 1)
txt = [n for n in nodes if n["kind"] == "text" and 90 <= n["bbox"][0] <= 200
       and 150 <= n["bbox"][1] <= 200]
check("text line detected", len(txt) >= 1)

# sub-threshold border recovery: the faint-bordered box has interior == bg, so
# connected-components can't see it; the border scan should recover it.
bscan = [n for n in nodes if n.get("from_border_scan") and near(n, 450, 530, 30)]
check("faint border container recovered", len(bscan) >= 1,
      f"from_border_scan nodes: {[n['bbox'] for n in nodes if n.get('from_border_scan')]}")
if bscan:
    bb = bscan[0]["bbox"]
    check("border box width ~500", abs(bb[2] - 500) <= 16, f"got {bb[2]}")
    check("border box height ~60", abs(bb[3] - 60) <= 16, f"got {bb[3]}")

# stacked same-x faint boxes must each be recovered separately (not merged into
# one tall column, not dropped for being short)
all_b = [n for n in nodes if n.get("from_border_scan")]
stack_top = [n for n in all_b if near(n, 350, 380, 30)]    # 300x40 short box
stack_mid = [n for n in all_b if near(n, 350, 445, 30)]    # 300x50 box
check("stacked short box recovered", len(stack_top) >= 1,
      f"bscan boxes: {[[round(v) for v in n['bbox']] for n in all_b]}")
check("stacked mid box recovered", len(stack_mid) >= 1)
if stack_top:
    check("short box height ~40 (not merged down the column)",
          abs(stack_top[0]["bbox"][3] - 40) <= 14, f"got {stack_top[0]['bbox'][3]}")

print("integration: annotate / scaffold / diff")
r = run("annotate", spec_path, "--out", os.path.join(SAMPLES, "sample1.annotated.png"))
check("annotate exits 0", r.returncode == 0, r.stderr.strip())
check("annotated png exists", os.path.exists(os.path.join(SAMPLES, "sample1.annotated.png")))

scaf = os.path.join(SAMPLES, "sample1.scaffold.html")
r = run("scaffold", spec_path, "--out", scaf)
check("scaffold exits 0", r.returncode == 0, r.stderr.strip())
html = open(scaf).read()
check("scaffold has #screen 800px", "#screen" in html and "width:800" in html)

r = run("diff", sample, sample)
check("diff identity == 0.00", "0.00/100" in r.stdout, r.stdout.strip())

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
