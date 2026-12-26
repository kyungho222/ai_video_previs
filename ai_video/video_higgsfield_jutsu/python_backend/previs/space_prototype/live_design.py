"""Opt-in Gemma direction for an already confirmed prototype layout."""

import json
import os

import httpx
from dotenv import dotenv_values

from ...integrations.model_client import request_openai
from ...scene.contract_validation import contract_issues
from ...scene.scene_response_adapter import extract_scene_object


def selection_body(packet, model):
    connected_route = (" For travel across two or more connected rooms, select relation at, set the final "
                       "registered destination mark as targetId and set viaAreaId to null. The server routes "
                       "through the shared openings. Use along only for action within one walkable area."
                       if packet["input"].get("connections") else "")
    return {"model": model, "instructions": packet["instructions"] + connected_route + " For every walk or run, provide a goal. "
            "For along, choose a destination mark in the named walkable area. "
            "For near, use a fixture with an approach mark. Use registered IDs. "
            "For turn_body, set target to the registered world object or floor mark the actor turns toward. "
                "For an action already named in previewModules, blockingAction must equal action or be null. "
                "When the story specifies a gaze target, do not redirect it to the camera. "
                "Every required source ID must appear on a corresponding action. "
            "Respect approved shot windows and preserve each original requirement ID. "
            "Use sequential actions for stopping, sitting and rising. Set goal null for stationary actions.",
            "input": json.dumps(packet["input"], ensure_ascii=False),
            "text": {"format": {"type": "json_schema", "strict": True, "name": "space_previs_actions",
                                "schema": packet["schema"]}}}


async def design_selection(packet, root):
    config = {**dotenv_values(root / ".env"), **dotenv_values(root / "ai_video/video_higgsfield_jutsu/.env"),
              **os.environ}
    usage = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15)) as client:
        response = await request_openai(
            client, config.get("OPENAI_API_KEY"), "responses",
            selection_body(packet, "google/gemma-4-26B-A4B-it"), lambda *_: None, stage_label="공간 프리비즈 독립 설계", shortform=False,
            allow_fallback=False, usage_sink=usage.append, max_attempts=1)
    selection = extract_scene_object(response)
    issues = contract_issues(selection, packet["schema"])
    if issues:
        raise ValueError(f"Gemma direction violates the schema at {issues[0]['path']}.")
    if any((row["blockingAction"] or row["action"]) in ("walk", "run") and row["goal"] is None
           for row in selection["actions"]):
        raise ValueError("Gemma omitted the spatial goal of a walking or running action.")
    return {"selection": selection, "usage": usage}
