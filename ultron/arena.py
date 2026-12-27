"""Offline Skydive-Arena visual baseline. Only screenshots and mouse during play."""
import argparse
import base64
import os

import httpx
from dotenv import load_dotenv
import io
import json
import time
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright


def gaps(image):
    """Find separated snow banks from their bright snow and blue ice edges."""
    rgb = np.asarray(image.convert("RGB"), dtype=int)
    h, w = rgb.shape[:2]
    start, stop, delta = int(h*.48), int(h*.83), int(h*.06)
    r, g, b = rgb[start:stop].transpose(2, 0, 1)
    white = (r > 223) & (g > 219) & (b > 226)
    r, g, b = rgb[start+delta:stop+delta].transpose(2, 0, 1)
    ice = white & (b > 201) & (g > 168) & (b-r > 32)
    columns = np.where(ice.any(axis=0))[0]
    heights = ice.argmax(axis=0) + start
    banks = [bank for bank in np.split(columns, np.flatnonzero(np.diff(columns) > w*.02)+1)
             if len(bank) > w*.04]
    for left, right in zip(banks, banks[1:]):
        x, end = int(left[-1]), int(right[0])
        if w*.06 < end-x < w*.36:
            yield x, int(heights[x])+6, end, int(heights[end])+6


def play(page, level):
    stage = page.locator("#stage canvas").first
    stage.wait_for()
    deadline = time.monotonic() + 100
    count = 0
    previous = []
    while not page.is_visible("#download"):
        if time.monotonic() > deadline:
            raise TimeoutError("No Arena report after 100 seconds")
        box = stage.bounding_box()
        if not box:
            page.wait_for_timeout(150)
            continue
        image = Image.open(io.BytesIO(page.screenshot(clip=box)))
        current = list(gaps(image))
        for x, y, end, target in current:
            if any(-250 < x - prev < 38 for prev in previous) or x < image.width * .22:
                continue
            if not stage.is_visible():
                break
            count += 1
            mouse = page.mouse
            mouse.move(box["x"]+x-50, box["y"]+y)
            mouse.down()
            try:
                for step in range(1, 13):
                    t = step / 12
                    mouse.move(box["x"]+x-50+(end-x+100)*t,
                               box["y"]+y+(target-y)*t-248*t*(1-t))
            finally:
                mouse.up()
        previous = [x for x, *_ in current]
        if count >= (3 if level <= 2 else 4 if level <= 4 else 5):
            break
        page.wait_for_timeout(350)


def apply_drag(mouse, drag):
    if not isinstance(drag, list) or not 2 <= len(drag) <= 32:
        raise ValueError("Expected 2 to 32 points")
    for point in drag:
        if not isinstance(point, list) or len(point) != 2 or not all(type(n) is int for n in point):
            raise ValueError("Expected integer coordinate pairs")
        if not (0 <= point[0] < 1280 and 0 <= point[1] < 800):
            raise ValueError("Drag outside Arena viewport")
    mouse.move(*drag[0])
    mouse.down()
    try:
        for point in drag[1:]:
            mouse.move(*point, steps=4)
    finally:
        mouse.up()


def model_play(page, prompt, budget):
    """Use the configured Ultron vision model. Never execute generated code."""
    endpoint = os.environ["LLM_BASE_URL"].rstrip("/")
    model = os.environ["LLM_MODEL"]
    key = os.getenv("OPENROUTER_API_KEY" if "openrouter.ai" in endpoint else "LLM_API_KEY", "")
    instructions = (prompt + " Start has already been clicked. Image is 1280x800. "
                    'Return only JSON {"drag":[[x,y],[x,y],...]} for one stroke, '
                    '2 to 32 points, or {"drag":[]} to wait. No prose.')
    with httpx.Client(timeout=12, headers={"Authorization": "Bearer " + (key or "local")}) as client:
        for _ in range(budget):
            if page.is_visible("#download"):
                return
            image = base64.b64encode(page.screenshot(type="jpeg", quality=85)).decode()
            content = [{"type":"text", "text":instructions},
                       {"type":"image_url", "image_url":{"url":"data:image/jpeg;base64,"+image}}]
            result = client.post(endpoint + "/chat/completions", json={
                "model":model, "messages":[{"role":"user", "content":content}], "max_tokens":320})
            result.raise_for_status()
            drag = json.loads(result.json()["choices"][0]["message"]["content"])["drag"]
            if page.is_visible("#download"):
                return
            if drag:
                apply_drag(page.mouse, drag)
            page.wait_for_timeout(250)


def validate(data, level):
    if (data.get("role") != "agent" or data.get("mode") != "single"
            or data.get("id") != "penguin" or data.get("level") != level
            or data.get("voided") is not False or not 0 <= data["score"] <= 1000):
        raise ValueError("Invalid or voided Arena result")
    return data["score"]


def trial(root, level, report, budget=0):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, offline=True)
        page.set_default_timeout(6000)
        page.goto((root / "index.html").resolve().as_uri() + "?lang=en#penguin")
        page.click("#choose")
        for name, value in [("mode", "single"), ("role", "agent"), ("level", level)]:
            page.click(f'#{name} [data-value="{value}"]')
        page.fill("#nickname", "Ultron model" if budget else "Ultron visual baseline")
        page.click("#save")
        if budget:
            page.click("#agentGuide")
            prompt = page.input_value("#prompt")
            page.click("#close")
        page.click("#start")
        if budget:
            model_play(page, prompt, budget)
        else:
            play(page, level)
        page.wait_for_selector("#download", timeout=98000)
        with page.expect_download() as event:
            page.click("#download")
        data = json.loads(event.value.path().read_text(encoding="utf8"))
        score = validate(data, level)
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(data, indent=2), encoding="utf8")
        policy = os.environ["LLM_MODEL"] if budget else "visual baseline"
        print(f"Penguin L{level} {policy}: {score}/1000, passed={data['pass']}, {report}")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--level", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--report", type=Path, default=Path("agent-state/arena.json"))
    parser.add_argument("--model-calls", type=int, default=0, metavar="N",
                        help="Use LLM_BASE_URL and LLM_MODEL, sending up to N game screenshots")
    args = parser.parse_args()
    if not 0 <= args.model_calls <= 100:
        parser.error("Use 0 to 100 model calls")
    if args.model_calls:
        load_dotenv(Path(__file__).resolve().parent / ".env")
    trial(args.root, args.level, args.report, args.model_calls)
