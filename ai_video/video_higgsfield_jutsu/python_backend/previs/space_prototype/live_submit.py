"""Submit an approved independent preview using the existing WAN adapter."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import time

from dotenv import dotenv_values

from ...video.camera_mp4 import inspect_camera_mp4
from ...video.models import video_adapters
from .pipeline import ROOT, read, write


async def submit(folder, region, resolution):
    receipt = folder / "wan-submission.json"
    if receipt.exists():
        raise ValueError("A submission already exists. Check its status before any new request.")
    report = read(folder / "report.json")
    if report.get("renderReview") != "passed":
        raise ValueError("A verified Blender preview is required before submission.")
    reference = folder / "space" / "previs.mp4"
    video = inspect_camera_mp4(reference, "wan")
    duration = round(video["duration"])
    if abs(video["duration"] - duration) > .05 or duration < 1:
        raise ValueError("This comparison requires a whole-second preview duration.")
    config = {**dotenv_values(ROOT / ".env"), **dotenv_values(ROOT / "ai_video/video_higgsfield_jutsu/.env"),
              **os.environ}
    client = video_adapters(config)["wan"]
    if not client.configured:
        raise ValueError("WAN is not configured.")
    delivery = read(folder / "11_delivery.json")["data"]
    approved = read(folder / "01_input.json")["data"]["input"]["story"]
    prompt = approved + "\n\n" + delivery["withPrevis"]
    record = {"state": "uploading", "provider": "wan", "model": client.capabilities.model, "region": region,
              "reference": video, "referenceSha256": hashlib.sha256(reference.read_bytes()).hexdigest(),
              "promptCharacters": len(prompt), "resolution": resolution, "mode": "reference_video"}
    with receipt.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False)
    start = time.monotonic()
    upload = await client.upload(reference, region)
    record["state"] = "submitting"
    write(receipt, record)
    task = await client.submit(upload, prompt, duration, resolution, region, ratio="16:9",
                               final_prompt=prompt, reference_mode="video", generate_audio=False)
    record.update(state="accepted", taskId=task, seconds=time.monotonic() - start)
    write(receipt, record)
    print(task, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--region", required=True)
    parser.add_argument("--resolution", default="480P")
    args = parser.parse_args()
    asyncio.run(submit(args.folder.resolve(), args.region, args.resolution))
