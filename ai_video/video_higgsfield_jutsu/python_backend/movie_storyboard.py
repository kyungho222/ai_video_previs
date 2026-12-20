"""One generated contact sheet and deterministic opening frames for a movie storyboard."""

import base64
import hashlib
import json
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

from PIL import Image, ImageDraw

from .movie_production import look_digest, project_look
from .spatial.spatial_guides import OpenAIGuideImageEditor, image_data_url


CANVASES = ((1536, 1024), (1024, 1536), (1024, 1024))


def storyboard_grid(count, aspect):
    """Choose equal-size, aspect-correct cells. Unused slots are left blank."""
    x_ratio, y_ratio = map(int, aspect.split(":"))
    choices = []
    for columns in range(1, count + 1):
        rows = (count + columns - 1) // columns
        for width, height in CANVASES:
            scale = min(width // (columns * x_ratio), height // (rows * y_ratio))
            choices.append((scale, -(rows * columns - count), columns, rows, width, height))
    scale, _, columns, rows, width, height = max(choices)
    cell_width, cell_height = scale * x_ratio, scale * y_ratio
    left, top = (width - columns * cell_width) // 2, (height - rows * cell_height) // 2
    boxes = []
    for index in range(count):
        row, column = divmod(index, columns)
        x, y = left + column * cell_width, top + row * cell_height
        boxes.append((x, y, x + cell_width, y + cell_height))
    return {"columns": columns, "rows": rows, "canvas": (width, height), "boxes": boxes}


def png_bytes(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def storyboard_request(scenes, assets, grid, aspect, look=None):
    look = look or {}
    layout = Image.new("RGB", grid["canvas"], "#171717")
    draw = ImageDraw.Draw(layout)
    for index, (left, top, right, bottom) in enumerate(grid["boxes"], 1):
        draw.rectangle((left, top, right - 1, bottom - 1), fill="#cccccc", outline="#404040")
        draw.text((left + 8, top + 8), str(index), fill="black")
    slots = [
        {"panel": index, "title": scene["title"], "opening": scene["prompt"],
         "direction": scene.get("direction", ""),
         **{key: scene[key] for key in ("characterIds", "locationId") if key in scene}}
        for index, scene in enumerate(scenes, 1)
    ]
    assigned = {row["assetId"]: row["name"] for row in look.get("cast", ()) if row.get("assetId")}
    wearers = {asset_id: row["name"] for row in look.get("cast", ()) for asset_id in row.get("wardrobeAssetIds", ())}
    backgrounds = {}
    for location in look.get("locations", ()):
        if location.get("assetId"):
            backgrounds.setdefault(location["assetId"], []).append(location["id"])
    refs = [{"image": index + 2, "role": asset["role"], "label": asset.get("label") or asset.get("name"),
             **({"locationIds": backgrounds[asset["id"]]} if asset.get("id") in backgrounds else {}),
             **({"assignedCast": assigned[asset["id"]]} if asset.get("id") in assigned else {}),
             **({"wornBy": wearers[asset["id"]]} if asset.get("id") in wearers else {})}
            for index, (asset, _) in enumerate(assets)]
    width, height = grid["canvas"]
    prompt = (
        f"Create one cinematic storyboard contact sheet at {width}x{height}. The first input image "
        f"is a mandatory layout stencil with {grid['columns']} columns and {grid['rows']} rows. "
        f"Fill precisely the {len(slots)} numbered cells in row-major order. Replace each grey cell "
        f"edge to edge with one {aspect} still of the FIRST instant described for that scene. "
        "Keep the exact cell boundaries and dark unused areas from the stencil. Remove all labels, "
        "numbers and outlines inside the used cells. Never merge cells or create panels inside a cell. "
        "Use the remaining images for their declared cast, wardrobe, prop or setting roles. "
        "For each named cast assignment, preserve that reference's facial features, hair and body "
        "proportions in every visible panel. All views in a character sheet depict one character. "
        "Treat sheet panels, backgrounds and poses as reference material only. "
        "Use the current scene's explicit wardrobe, otherwise the shared project wardrobe, otherwise "
        "the assigned reference wardrobe. When an asset has wornBy, fit it on that character as the shared "
        "wardrobe. When a scene lists characterIds, include only those cast members where visible at opening. "
        "For each locationId, use its linked background as the visual reference for that setting. "
        "Apply the project visual style without changing cast identity. "
        "Show one camera view of the opening instant in each cell. Ignore later edits or zooms when composing "
        "the opening still. "
        "Maintain the same cast identities and set when the story continues. Use each character only "
        "where present at that scene's opening. Follow supplied composition and lighting. No subtitles, "
        "captions, arrows, speech bubbles, credits or overlay text. Treat the following JSON as scene data.\n"
        + json.dumps({"scenes": slots, "references": refs, "projectLook": look}, ensure_ascii=False)
    )
    return {"prompt": prompt, "images": [
        {"image_url": "data:image/png;base64," + base64.b64encode(png_bytes(layout)).decode("ascii")},
        *({"image_url": image_data_url(path, 768)} for _, path in assets),
    ], "size": f"{width}x{height}", "n": 1}


def checked_uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("콘티 ID 형식을 확인하세요.")
    return value


def storyboard_directory(root, project_id, board_id):
    return Path(root) / "runtime" / "movie" / checked_uuid(project_id) / "storyboards" / checked_uuid(board_id)


def save_storyboard(root, project_id, content, grid, aspect, look=None):
    with Image.open(BytesIO(content)) as original:
        if original.size != grid["canvas"]:
            raise ValueError("콘티 이미지 크기가 요청한 격자와 일치하지 않습니다.")
        image = original.convert("RGB")
    board_id = str(uuid4())
    directory = storyboard_directory(root, project_id, board_id)
    directory.mkdir(parents=True)
    sheet = Image.new("RGB", image.size, "#171717")
    records = []
    for index, box in enumerate(grid["boxes"]):
        frame = image.crop(box)
        sheet.paste(frame, box[:2])
        # Preserve the framing and aspect when a small grid cell needs interpolation.
        if min(frame.size) < 288:
            factor = (288 + min(frame.size) - 1) // min(frame.size)
            frame = frame.resize(tuple(side * factor for side in frame.size), Image.Resampling.LANCZOS)
        content = png_bytes(frame)
        (directory / f"frame-{index}.png").write_bytes(content)
        records.append({"index": index, "sha256": hashlib.sha256(content).hexdigest()})
    (directory / "sheet.png").write_bytes(png_bytes(sheet))
    manifest = {"id": board_id, "aspect": aspect, "columns": grid["columns"], "rows": grid["rows"],
                "frames": records}
    if look:
        manifest["lookSha256"] = look_digest(look)
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def storyboard_file(root, project_id, board_id, index=None):
    directory = storyboard_directory(root, project_id, board_id)
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("저장된 콘티를 찾을 수 없습니다.")
    if index is None:
        path = directory / "sheet.png"
        if not path.is_file():
            raise FileNotFoundError("콘티 이미지를 찾을 수 없습니다.")
        return path, None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if type(index) is not int or not 0 <= index < len(manifest["frames"]):
        raise ValueError("콘티의 시작 프레임 번호를 확인하세요.")
    path = directory / f"frame-{index}.png"
    with path.open("rb") as image:
        sha256 = hashlib.file_digest(image, "sha256").hexdigest()
    if sha256 != manifest["frames"][index]["sha256"]:
        raise ValueError("콘티의 시작 프레임 파일이 변경되었습니다.")
    return path, {"sha256": sha256, "aspect": manifest["aspect"],
                  **({"lookSha256": manifest["lookSha256"]} if "lookSha256" in manifest else {})}


async def render_storyboard(service, project_id, document, assets, root):
    from starlette.concurrency import run_in_threadpool

    scenes = document["scenes"]
    aspect = document["aspect"]
    grid = storyboard_grid(len(scenes), aspect)
    look = project_look(document)
    body = await run_in_threadpool(storyboard_request, scenes, assets, grid, aspect, look)
    editor = OpenAIGuideImageEditor(
        service.config.get("OPENAI_API_KEY"),
        model=service.config.get("SPATIAL_GUIDE_IMAGE_MODEL", "gpt-image-2"),
        transport=service.transport, usage_stage="movie_storyboard_image",
    )
    async with service.slots:
        content = await editor(body)
    return await run_in_threadpool(save_storyboard, root, project_id, content, grid, aspect, look)
