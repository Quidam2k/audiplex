"""#7629 rebuild the web icons (PNG for the manifest, ICO for the desktop shortcut) from icon.svg. Run after editing icon.svg.

Usage: python server/scripts/make_web_icons.py
"""

import base64
import io
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parent.parent / "audiplex" / "web"


def main():
    png_512 = WEB / "icon-512.png"
    png_192 = WEB / "icon-192.png"
    ico = WEB / "audiplex.ico"
    svg = base64.b64encode((WEB / "icon.svg").read_bytes()).decode("ascii")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(
            viewport={"width": 512, "height": 512}, device_scale_factor=1
        )
        page.set_content(
            '<!doctype html><body style="margin:0;background:transparent">'
            f'<img src="data:image/svg+xml;base64,{svg}" width="512" height="512"'
            ' style="display:block" alt=""></body>',
            wait_until="load",
        )
        screenshot = page.screenshot(path=png_512, omit_background=True)
        browser.close()

    with Image.open(io.BytesIO(screenshot)) as rendered:
        rgba = rendered.convert("RGBA")
        rgba.resize((192, 192), Image.Resampling.LANCZOS).save(png_192)
        rgba.save(
            ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                        (64, 64), (128, 128), (256, 256)]
        )

    for path in (png_512, png_192, ico):
        print(f"{path.relative_to(WEB.parents[2]).as_posix()} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
