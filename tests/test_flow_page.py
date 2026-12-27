"""Which tile on the Flow page is the result: the page function of services/flow/bridge.py against HTML fixtures, in a
real browser that never leaves this file. Taken with the bridge from muse-flow2api, commit 8eb5696 (MIT).
Runs itself with a Python that has playwright, as tests/test_ui_browser.py does."""
import re, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from services.flow.bridge import PAGE_JS  # noqa: E402

ASB = "https://flow.google.com/asb/"
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="640"/>'


def img(asset, size="s1600-rw", cls=""):
    return f'<img class="{cls}" src="{ASB}{asset}={size}">'


def chip(asset, kind="image"):
    return (f'<flow-chat-ingredient-row><flow-{kind}-ingredient-chip>{img(asset, "s64")}'
            f"</flow-{kind}-ingredient-chip></flow-chat-ingredient-row>")


def image_tile(asset):
    return f"<flow-image-tile>{img(asset)}</flow-image-tile>"


def video_tile(asset, playing=""):
    video = f'<video src="{ASB}{playing}=m18"></video>' if playing else ""
    return f"<flow-video-tile>{img(asset, cls='thumbnail')}{video}</flow-video-tile>"


# A: chat with a result gallery. B: a project grid where the upload is itself a tile.
def layout_a(chips, tiles):
    return f"<flow-chat-feed>{chips}<flow-chat-media-gallery>{''.join(tiles)}</flow-chat-media-gallery></flow-chat-feed>"


def layout_b(chips, tiles):
    return f"<main>{''.join(tiles)}</main><aside>{chips}</aside>"


def main(shell):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": shell} if shell else {"channel": "msedge"}))
        page = browser.new_page()
        html = {"body": ""}
        # An asset named like "res-288x512" is served at that size; any other is 640x640.
        def svg(url):
            if "broken" in url:
                return ""
            size = re.search(r"-(\d+)x(\d+)=", url)
            return SVG.replace('"640" height="640"', f'"{size[1]}" height="{size[2]}"') if size else SVG

        page.route("**/*", lambda route: route.fulfill(content_type="image/svg+xml", body=svg(route.request.url))
                   if "/asb/" in route.request.url else route.fulfill(content_type="text/html", body=html["body"]))

        def scan(body, **args):
            html["body"] = "<!doctype html>" + body
            page.goto("https://flow.google.com/project/x")
            page.wait_for_function("[...document.images].every((i) => i.complete)"
                                   " && [...document.querySelectorAll('video')].every((v) => v.currentSrc)")
            return page.evaluate("(a) => {" + PAGE_JS + "return flowScan(a); }",
                                 {"files": 1, "approved": True, "known": [], "before": [], "want": 1, **args})

        for layout in (layout_a, layout_b):
            name = layout.__name__
            source, result = image_tile("src1"), image_tile("res1")
            assert scan(layout(chip("src1"), [source]))["image"] is None, name
            assert scan(layout("", [source]))["image"] is None, name + " before the chip shows"
            got = scan(layout(chip("src1"), [source, result]))
            assert got["image"] == ASB + "res1=s1600-rw" and got["chips"] == 1, (name, got)

            source, result = video_tile("vsrc"), video_tile("vres")
            body = layout(chip("other", "video"), [source])
            before = scan(body, approved=False)
            assert before["tiles"] == 0 and before["at"] is None and "vsrc" in "".join(before["ids"]), (name, before)
            known = [ASB + "vsrc"]
            got = scan(layout(chip("other", "video"), [source]), known=known, scroll=True)
            assert got["tiles"] == 0 and not got["thumbnail"] and got["at"] is None, (name, got)
            got = scan(layout(chip("other", "video"), [source, result]), known=known, scroll=True)
            assert got["tiles"] == 1 and got["thumbnail"] and got["at"], (name, got)
            playing = [video_tile("vsrc", "play-source"), video_tile("vres", "play-result")]
            got = scan(layout(chip("other", "video"), playing), known=known)
            assert got["player"] == ASB + "play-result=m18", (name, got)

        # without files nothing is filtered
        assert scan(layout_b("", [image_tile("res1")]), files=0)["image"] == ASB + "res1=s1600-rw"
        # The project page shows thumbnails: a 9:16 result is 288x512, only its longer side passes 300.
        source, result = (f"<flow-image-tile>{img(a, 's512-rw')}</flow-image-tile>" for a in ("src-286x512", "res-288x512"))
        got = scan(layout_b(chip("src-286x512"), [result, source]), want=9 / 16)
        assert got["image"] == ASB + "res-288x512=s512-rw", got
        assert scan(layout_b(chip("src-286x512"), [source]), want=9 / 16)["image"] is None
        # An image that is not taken for the result, of another shape or not loaded, is still seen: it was made.
        for name in ("res-900x400", "broken"):
            got = scan(layout_b(chip("src1"), [image_tile("src1"), image_tile(name)]))
            assert got["image"] is None and got["fresh"] == 1, (name, got)
            got = scan(layout_b(chip("src1"), [image_tile("src1"), image_tile(name)]), before=[f"{ASB}{name}=s1600-rw"])
            assert got["fresh"] == 0, (name, got)
        browser.close()


def test_the_result_is_found_and_no_source_is_taken_for_it():
    from test_ui_browser import browser
    python, shell = browser()
    done = subprocess.run([python, __file__, shell], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


if __name__ == "__main__":
    main(sys.argv[1])
