"""Persistent, explicitly registered outfit reference images for WAN."""

import asyncio
import hashlib
import json
import os
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path

from ..assets.character_direction import _wardrobe_comparison_name
from ..assets.character_profiles import runtime_worn_style, save_runtime_worn_style
from .errors import AssetError


def style_key(value):
    if not isinstance(value, str):
        return ""
    value = _wardrobe_comparison_name(unicodedata.normalize("NFKC", value).casefold())
    return "".join(value.split())


def _index(assets, character_id, name, account):
    key = hashlib.sha256(json.dumps([account, character_id, style_key(name)]).encode()).hexdigest()
    return assets.root / "worn-styles" / (key + ".json")


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _saved_style(assets, character, index, source):
    try:
        record = runtime_worn_style(assets, character, index.stem)
        if record is None:
            if index.is_symlink():
                return None
            record = json.loads(index.read_text(encoding="utf-8"))
        if record["characterSha256"] != _digest(source):
            return None
        asset, path = assets.get(record["id"])
        if record["sha256"] == _digest(path):
            return {**record, "asset": asset, "path": path}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


@asynccontextmanager
async def _registration_lock(path):
    """A per-style process lock held only for explicit registration."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise AssetError("스타일 잠금 경로를 사용할 수 없습니다.")
    with path.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        if os.name == "nt":
            import msvcrt

            def acquire():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        deadline = asyncio.get_running_loop().time() + 260
        while True:
            try:
                acquire()
                break
            except OSError:
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError("스타일 등록 완료 대기 시간을 초과했습니다.") from None
                await asyncio.sleep(0.25)
        yield


async def register_worn_style(assets, character_id, wardrobe_id, name, edit, *, account=None):
    from ..spatial.spatial_guides import image_data_url

    if not isinstance(name, str) or not style_key(name) or len(name) > 120 or any(ord(c) < 32 for c in name):
        raise AssetError("스타일 이름은 1~120자로 입력하세요.")
    character, source = await asyncio.to_thread(assets.get, character_id)
    wardrobe, outfit = await asyncio.to_thread(assets.get, wardrobe_id)
    if character["role"] != "character" or wardrobe["role"] != "object":
        raise AssetError("캐릭터 에셋과 사물 유형의 복장 에셋을 각각 선택하세요.")
    index = _index(assets, character_id, name, account)
    lock_path = assets.root / "worn-styles" / (index.stem[:24] + ".lock")
    async with _registration_lock(lock_path):
        existing = await asyncio.to_thread(_saved_style, assets, character, index, source)
        outfit_sha = await asyncio.to_thread(_digest, outfit)
        if existing:
            if existing["wardrobeAssetId"] != wardrobe_id:
                raise AssetError("이 캐릭터에 같은 이름의 다른 복장이 등록되어 있습니다.")
            if existing["wardrobeSha256"] == outfit_sha:
                record = {key: value for key, value in existing.items() if key not in ("asset", "path")}
                await asyncio.to_thread(save_runtime_worn_style, assets, character, index.stem, record)
                return {**record, "reused": True}

        source_sha = await asyncio.to_thread(_digest, source)
        images = await asyncio.gather(*(asyncio.to_thread(image_data_url, path) for path in (source, outfit)))
        result = await edit({
            "images": [{"image_url": url} for url in images],
            "prompt": (
                "Create one full-body front-view reference photograph of the same single person in Image 1, "
                "wearing the complete outfit and accessories from Image 2. Preserve their face, hairstyle, "
                "age, skin tone and body proportions. Replace the original outfit. Fit the garment, shoes "
                "and headwear naturally to the body. Use a plain neutral background and even lighting. "
                "Show one complete person head to toe in a single frame, without panels, text or extra objects."
            ),
            "size": "1024x1536",
        })
        current = await asyncio.gather(
            asyncio.to_thread(_digest, source), asyncio.to_thread(_digest, outfit)
        )
        if current != [source_sha, outfit_sha]:
            raise AssetError("참조 생성 중 원본 에셋이 변경됐습니다.")
        saved = await asyncio.to_thread(assets.save, result, "character", f"{name.strip()}.png")
        record = {
            "id": saved["id"], "characterAssetId": character_id, "wardrobeAssetId": wardrobe_id,
            "characterSha256": source_sha, "wardrobeSha256": outfit_sha,
            "sha256": hashlib.sha256(result).hexdigest(), "name": name.strip(),
        }
        await asyncio.to_thread(save_runtime_worn_style, assets, character, index.stem, record)
        return {**record, "reused": False}


def project_worn_styles(repository, assets, timeline, bindings, duration, *, account=None):
    """Use saved styles only for a uniquely bound actor with one outfit throughout."""
    states = {row["id"]: row for row in (timeline or {}).get("states", ())}
    assignments = {}
    for scene in (timeline or {}).get("scenes", ()):
        for entry in scene["objects"]:
            row = states[entry["state"]]
            clothing = row["appearance"].get("clothing")
            if row.get("appearanceAuthority") != "registered_asset" and isinstance(clothing, str) and clothing:
                assignments.setdefault(entry["object"], []).append((*scene["time"], clothing))

    projected = []
    for asset in assets:
        projected.append(asset)
        if asset.get("role") != "character" or asset.get("characterLayout", "single") != "single":
            continue
        owners = {obj for link in bindings or () if link.get("status") == "linked"
                  and asset["id"] in link.get("assetIds", ()) for obj in link.get("objectIds", ())}
        if len(owners) != 1:
            continue
        runs = sorted(assignments.get(next(iter(owners)), ()))
        if not runs or runs[0][0] != 0 or runs[-1][1] != duration:
            continue
        if any(left[1] != right[0] for left, right in zip(runs, runs[1:])):
            continue
        names = {style_key(row[2]) for row in runs}
        if len(names) != 1:
            continue
        name = runs[0][2]
        index = _index(repository, asset["id"], name, account)
        record = _saved_style(repository, asset, index, Path(asset["path"]))
        if record:
            # If the request supplied a different outfit with the same name, keep that explicit asset.
            if any(item.get("role") == "object" and item["id"] != record["wardrobeAssetId"]
                   and style_key(item.get("label") or Path(item.get("name", "")).stem) in names for item in assets):
                continue
            projected[-1] = {**asset, **{key: record["asset"][key] for key in ("mediaType", "width", "height")},
                             "path": record["path"], "sha256": record["sha256"],
                             "sourceSha256": record["characterSha256"], "wornStyleReferenceId": record["id"]}
    return projected


