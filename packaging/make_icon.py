"""Draw the app icon (a quadcopter over a cut timeline) and build build/icon.icns."""
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
S = 2048                    # drawn at 2x, downscaled for anti-aliasing


def bgr(hexs):
    h = hexs.lstrip("#")
    return (int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16))


def rounded_mask(size, inset, radius):
    m = np.zeros((size, size), np.uint8)
    a, b = inset, size - inset
    cv2.rectangle(m, (a + radius, a), (b - radius, b), 255, -1)
    cv2.rectangle(m, (a, a + radius), (b, b - radius), 255, -1)
    for cx, cy in ((a + radius, a + radius), (b - radius, a + radius), (a + radius, b - radius), (b - radius, b - radius)):
        cv2.circle(m, (cx, cy), radius, 255, -1, cv2.LINE_AA)
    return m


def draw():
    img = np.zeros((S, S, 3), np.float32)
    # background: deep blue-grey vertical gradient
    top, bot = np.array(bgr("#26364a"), np.float32), np.array(bgr("#111418"), np.float32)
    t = np.linspace(0, 1, S)[:, None, None]
    img[:] = top * (1 - t) + bot * t
    img = img.astype(np.uint8)
    lw = 36
    # quadcopter, seen from above
    cx, cy, arm = S // 2, int(S * 0.39), int(S * 0.155)
    rotors = [(cx - arm, cy - arm), (cx + arm, cy - arm), (cx - arm, cy + arm), (cx + arm, cy + arm)]
    for x, y in rotors:
        cv2.line(img, (cx, cy), (x, y), bgr("#dde1e6"), lw, cv2.LINE_AA)
    for x, y in rotors:
        cv2.circle(img, (x, y), int(S * 0.085), bgr("#3d9be9"), 26, cv2.LINE_AA)
        cv2.circle(img, (x, y), 34, bgr("#dde1e6"), -1, cv2.LINE_AA)
    body = np.array([[cx - 85, cy - 110], [cx + 85, cy - 110], [cx + 108, cy + 110], [cx - 108, cy + 110]], np.int32)
    cv2.fillPoly(img, [body], bgr("#dde1e6"), cv2.LINE_AA)
    cv2.circle(img, (cx, cy - 50), 30, bgr("#26364a"), -1, cv2.LINE_AA)       # camera
    # timeline strip: pieces and markers
    y0, h = int(S * 0.70), int(S * 0.09)
    x0, x1 = int(S * 0.17), int(S * 0.83)
    cv2.rectangle(img, (x0, y0), (x1, y0 + h), bgr("#1d2025"), -1)
    for a, b, col in ((0.0, 0.42, "#2f86c8"), (0.48, 0.70, "#17a589"), (0.75, 1.0, "#2f86c8")):
        xa, xb = int(x0 + (x1 - x0) * a) + 10, int(x0 + (x1 - x0) * b) - 10
        cv2.rectangle(img, (xa, y0 + 14), (xb, y0 + h - 14), bgr(col), -1)
    for p, col in ((0.45, "#e0524c"), (0.725, "#f0a33c")):
        xm = int(x0 + (x1 - x0) * p)
        cv2.rectangle(img, (xm - 16, y0 - 70), (xm + 16, y0 - 14), bgr(col), -1)
    # macOS shape: rounded square with margin, transparent outside
    mask = rounded_mask(S, int(S * 0.098), int(S * 0.18))
    rgba = np.dstack([img, mask])
    return cv2.resize(rgba, (1024, 1024), interpolation=cv2.INTER_AREA)


def main():
    out = ROOT / "build"
    iconset = out / "icon.iconset"
    iconset.mkdir(parents=True, exist_ok=True)
    big = draw()
    cv2.imwrite(str(out / "icon.png"), big)
    for n in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = n * scale
            cv2.imwrite(str(iconset / f"icon_{n}x{n}{'@2x' if scale == 2 else ''}.png"),
                        cv2.resize(big, (px, px), interpolation=cv2.INTER_AREA))
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "icon.icns")], check=True)
    print(out / "icon.icns")


if __name__ == "__main__":
    sys.exit(main())
