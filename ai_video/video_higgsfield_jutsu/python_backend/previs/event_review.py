"""Review a scenario or archived scene without invoking the previs workflow."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
import httpx

from .required_events import analyze, review_consistency
from ai_video.model_gateway import routed_post


def read_source(path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.casefold() == ".json":
        record = json.loads(text)
        text = record.get("scenePrompt") or record["request"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("scenario source is empty or invalid")
    return text


async def review(path, model, reviewer, repeat):
    source = read_source(path)
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10)) as client:
        async def request(endpoint, body, *, stage_label):
            try:
                response = await routed_post(
                    client, os.getenv("OPENAI_API_KEY"), endpoint, body,
                    allow_fallback=False, retry_primary_read_timeout=False,
                )
                response.raise_for_status()
                return response.json()
            except httpx.HTTPError as error:
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                raise RuntimeError(f"{stage_label}: HTTP {status or 'unavailable'}") from None

        runs = [await analyze(source, request=request, model=model, reviewer_model=reviewer)
                for _ in range(repeat)]
        consistency = await review_consistency(runs, request=request, model=reviewer or model)
    return {"source": str(path), "model": model, "reviewerModel": reviewer or model,
            "runs": runs, "consistency": consistency}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--model", default="google/gemma-4-26B-A4B-it")
    parser.add_argument("--reviewer-model")
    parser.add_argument("--repeat", type=int, default=1, choices=range(1, 6))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    load_dotenv(override=False)
    report = asyncio.run(review(args.source, args.model, args.reviewer_model, args.repeat))
    data = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(data + "\n", encoding="utf-8")
    else:
        sys.stdout.write(data + "\n")


if __name__ == "__main__":
    main()
