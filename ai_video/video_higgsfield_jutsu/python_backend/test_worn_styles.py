import asyncio
import json
from io import BytesIO

import pytest
from PIL import Image

from .video.errors import AssetError
from .video.media import VideoAssets
from .video.worn_styles import register_worn_style, project_worn_styles


def png(color):
    output = BytesIO()
    Image.new("RGB", (256, 256), color).save(output, format="PNG")
    return output.getvalue()


def test_register_once_and_reuse_by_actor_and_style(tmp_path):
    asyncio.run(_register_once_and_reuse_by_actor_and_style(tmp_path))


async def _register_once_and_reuse_by_actor_and_style(tmp_path):
    assets = VideoAssets(tmp_path)
    actor = assets.save(png("pink"), "character", "actor.png")
    costume = assets.save(png("red"), "object", "suit.png")
    profiles_path = assets.root.parent / "character_profiles.json"
    profile_key = f"asset:{actor['id']}"
    voice = {"language": "ko"}
    profiles_path.write_text(json.dumps({profile_key: {"voice": voice}}), encoding="utf-8")
    calls = []

    async def edit(body):
        calls.append(body)
        await asyncio.sleep(0.03)
        return png("red")

    first, again = await asyncio.gather(
        register_worn_style(assets, actor["id"], costume["id"], "산타복", edit, account="testchatbot1"),
        register_worn_style(assets, actor["id"], costume["id"], "산타 복장", edit, account="testchatbot1"),
    )
    assert first["id"] == again["id"]
    assert {first["reused"], again["reused"]} == {True, False}
    assert len(calls) == 1
    assert len(calls[0]["images"]) == 2
    stored = json.loads(profiles_path.read_text(encoding="utf-8"))
    profile = stored[profile_key]
    assert profile["voice"] == voice
    (index_key, record), = profile["wornStyles"].items()
    assert record["id"] == first["id"]
    assert record["wardrobeAssetId"] == costume["id"]
    assert assets.get(first["id"])[1].parent == assets.root

    source = {**actor, "path": assets.get(actor["id"])[1]}
    links = [{"status": "linked", "assetIds": [actor["id"]], "objectIds": ["woman_1"]}]
    assigned = {"object": "woman_1", "state": "wearing"}
    timeline = {
        "states": [{"id": "wearing", "appearance": {"clothing": "산타복"}, "appearanceAuthority": "user"}],
        "scenes": [{"time": [0, 15], "objects": [assigned]}],
    }
    other = assets.save(png("blue"), "character", "other.png")
    picked = {**other, "path": assets.get(other["id"])[1]}
    all_assets = [source, picked]
    reopened = VideoAssets(tmp_path)
    projected = project_worn_styles(reopened, all_assets, timeline, links, 15, account="testchatbot1")
    assert projected[1] == picked
    assert project_worn_styles(reopened, all_assets, timeline, links, 15) == all_assets
    assert projected[0]["path"].read_bytes() == png("red")
    assert projected[0]["id"] == actor["id"]
    assert source["path"].read_bytes() == png("pink")

    # A previously saved individual record stays usable and is copied on registration.
    profiles_path.write_text(json.dumps({profile_key: {"voice": voice}}), encoding="utf-8")
    old_path = assets.root / "worn-styles" / (index_key + ".json")
    old_path.write_text(json.dumps(record), encoding="utf-8")
    migrated = await register_worn_style(assets, actor["id"], costume["id"], "산타복", edit, account="testchatbot1")
    assert migrated["id"] == first["id"]
    assert len(calls) == 1
    assert json.loads(profiles_path.read_text(encoding="utf-8"))[profile_key]["wornStyles"][index_key] == record

    timeline["scenes"][0]["time"] = [5, 15]
    assert project_worn_styles(reopened, all_assets, timeline, links, 15, account="testchatbot1") == all_assets


def test_failed_style_generation_can_be_retried(tmp_path):
    asyncio.run(_failed_style_generation_can_be_retried(tmp_path))


async def _failed_style_generation_can_be_retried(tmp_path):
    assets = VideoAssets(tmp_path)
    actor = assets.save(png("pink"), "character", "actor.png")
    outfit = assets.save(png("red"), "object", "outfit.png")

    async def invalid_image(body):
        return b"not an image"

    async def valid_image(body):
        return png("red")

    with pytest.raises(AssetError):
        await register_worn_style(assets, actor["id"], outfit["id"], "산타복", invalid_image)
    saved = await register_worn_style(assets, actor["id"], outfit["id"], "산타복", valid_image)
    assert saved["reused"] is False
    assert assets.get(saved["id"])[1].read_bytes() == png("red")
