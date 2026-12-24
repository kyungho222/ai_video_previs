"""One generated contact sheet and deterministic opening frames for a movie storyboard."""

import base64
import hashlib
import json
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

import numpy as np
from PIL import Image, ImageDraw, ImageOps
from ai_video.image_settings import IMAGE_QUALITY

from .movie_production import look_digest, project_look
from .spatial.spatial_guides import OpenAIGuideImageEditor, image_data_url
from .video.errors import GuideError


CANVASES = ((1536, 1024), (1024, 1536), (1024, 1024))
GUTTER = 12
GUTTER_COLOR = "#ff00ff"
SHEET_BACKGROUND = "#171717"
STORYBOARD_STYLE = "pencil_sketch"


def storyboard_grid(count, aspect):
    """Choose equal-size, aspect-correct cells. Unused slots are left blank."""
    x_ratio, y_ratio = map(int, aspect.split(":"))
    choices = []
    for columns in range(1, count + 1):
        rows = (count + columns - 1) // columns
        for width, height in CANVASES:
            scale = min((width - (columns + 1) * GUTTER) // (columns * x_ratio),
                        (height - (rows + 1) * GUTTER) // (rows * y_ratio))
            choices.append((scale, -(rows * columns - count), columns, rows, width, height))
    scale, _, columns, rows, width, height = max(choices)
    cell_width, cell_height = scale * x_ratio, scale * y_ratio
    left = (width - columns * cell_width - (columns - 1) * GUTTER) // 2
    top = (height - rows * cell_height - (rows - 1) * GUTTER) // 2
    boxes = []
    for index in range(count):
        row, column = divmod(index, columns)
        x = left + column * (cell_width + GUTTER)
        y = top + row * (cell_height + GUTTER)
        boxes.append((x, y, x + cell_width, y + cell_height))
    return {"columns": columns, "rows": rows, "canvas": (width, height), "boxes": boxes}


def png_bytes(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def storyboard_request(scenes, assets, grid, aspect, look=None):
    look = look or {}
    layout = Image.new("RGB", grid["canvas"], GUTTER_COLOR)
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
        f"Create one hand-drawn graphite pencil storyboard contact sheet at {width}x{height}. The first input image "
        f"is a mandatory layout stencil with {grid['columns']} columns and {grid['rows']} rows. "
        f"Fill precisely the {len(slots)} numbered cells in row-major order. Replace each grey cell "
        f"edge to edge with one {aspect} still of the FIRST instant described for that scene. "
        "Keep every solid bright-magenta separator, border and unused cell from the stencil. "
        "Do not paint over the magenta strips or change their color or width. Remove all labels, "
        "numbers and outlines inside the used cells. Never span a separator, merge cells or create panels inside a cell. "
        "Inside each cell draw in grayscale on clean white paper with clear pencil contours and sparse gray shading. "
        "Keep faces and clothing details simple. Show actor placement, apparent scale, body orientation, "
        "head direction, eyelines, key props, fixed furniture, and camera framing. "
        "Use identifiable silhouettes across cells. Do not render photographs, realism, or color inside the panels. "
        "Use the remaining images for their declared cast, wardrobe, prop or setting roles. "
        "For each named cast assignment, preserve that reference's facial features, hair and body "
        "proportions in every visible panel. All views in a character sheet depict one character. "
        "Treat sheet panels, backgrounds and poses as reference material only. "
        "Use the current scene's explicit wardrobe, otherwise the shared project wardrobe, otherwise "
        "the assigned reference wardrobe. When an asset has wornBy, fit it on that character as the shared "
        "wardrobe. When a scene lists characterIds, include only those cast members where visible at opening. "
        "For each locationId, use its linked background as the visual reference for that setting. "
        "Interpret the project visual style as composition and lighting cues inside the pencil drawing. "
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
    ], "size": f"{width}x{height}", "quality": IMAGE_QUALITY, "n": 1}


def checked_uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("콘티 ID 형식을 확인하세요.")
    return value


def storyboard_directory(root, project_id, board_id):
    return Path(root) / "runtime" / "movie" / checked_uuid(project_id) / "storyboards" / checked_uuid(board_id)


def panel_spans(separator):
    """Return content intervals separated by a visible strip of the layout color."""
    edges = np.flatnonzero(np.diff(np.r_[False, ~separator, False]))
    return [(int(start), int(end)) for start, end in edges.reshape(-1, 2) if end - start >= 4]


def gutter_fringe(coverage):
    """Exclude only antialiased gutter pixels touching a detected panel edge."""
    return next((index for index, fraction in enumerate(coverage[:3]) if fraction < .20), 3)


def storyboard_frames(image, grid):
    """Read the rendered grid before producing any frame or contact sheet."""
    rgb = np.asarray(image, dtype=np.int16)
    red, green, blue = np.moveaxis(rgb, -1, 0)
    magenta = (red >= 165) & (blue >= 165) & (red - green >= 95) & (blue - green >= 95)
    rows = panel_spans(magenta.mean(axis=1) >= .96)
    if len(rows) != grid["rows"]:
        raise GuideError("콘티의 행 구분이 예상과 다릅니다. 합쳐지거나 누락된 장면 없이 콘티를 다시 생성해 주세요.")
    frames = []
    columns = grid["columns"]
    for row_index, (top, bottom) in enumerate(rows):
        first = row_index * columns
        expected = grid["boxes"][first:first + columns]
        strips = panel_spans(magenta[top:bottom].mean(axis=0) >= .96)
        if len(strips) != len(expected):
            raise GuideError(f"콘티 {row_index + 1}번째 줄의 장면 칸이 합쳐졌거나 누락됐습니다. 콘티를 다시 생성해 주세요.")
        for (left, right), (x0, y0, x1, y1) in zip(strips, expected):
            width, height = x1 - x0, y1 - y0
            width_scale, height_scale = (right - left) / width, (bottom - top) / height
            panel_mask = magenta[top:bottom, left:right]
            if (min(width_scale, height_scale) < .75
                    or min(width_scale, height_scale) / max(width_scale, height_scale) < .72
                    or panel_mask.mean() > .08):
                raise GuideError(f"콘티 {len(frames) + 1}번 장면의 프레임이 잘렸거나 비율이 어긋났습니다. 콘티를 다시 생성해 주세요.")
            horizontal = panel_mask.mean(axis=0)
            vertical = panel_mask.mean(axis=1)
            frames.append(image.crop((left + gutter_fringe(horizontal), top + gutter_fringe(vertical),
                                      right - gutter_fringe(horizontal[::-1]), bottom - gutter_fringe(vertical[::-1]))))
    return frames


def fit_panel(frame, size):
    fitted = ImageOps.contain(frame, size, Image.Resampling.LANCZOS)
    panel = Image.new("RGB", size, SHEET_BACKGROUND)
    panel.paste(fitted, ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2))
    return panel


def save_storyboard(root, project_id, content, grid, aspect, look=None):
    with Image.open(BytesIO(content)) as original:
        if original.size != grid["canvas"]:
            raise ValueError("콘티 이미지 크기가 요청한 격자와 일치하지 않습니다.")
        image = original.convert("RGB")
    frames = storyboard_frames(image, grid)
    board_id = str(uuid4())
    directory = storyboard_directory(root, project_id, board_id)
    directory.mkdir(parents=True)
    sheet = Image.new("RGB", image.size, SHEET_BACKGROUND)
    records = []
    for index, (frame, (left, top, right, bottom)) in enumerate(zip(frames, grid["boxes"])):
        width, height = right - left, bottom - top
        sheet.paste(fit_panel(frame, (width, height)), (left, top))
        factor = max(1, (288 + min(width, height) - 1) // min(width, height))
        content = png_bytes(fit_panel(frame, (width * factor, height * factor)))
        (directory / f"frame-{index}.png").write_bytes(content)
        records.append({"index": index, "sha256": hashlib.sha256(content).hexdigest()})
    (directory / "sheet.png").write_bytes(png_bytes(sheet))
    manifest = {"id": board_id, "style": STORYBOARD_STYLE, "aspect": aspect,
                "columns": grid["columns"], "rows": grid["rows"],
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
                  **({"style": manifest["style"]} if "style" in manifest else {}),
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
        transport=service.transport, usage_stage="movie_storyboard_image",
    )
    async with service.slots:
        content = await editor(body)
    return await run_in_threadpool(save_storyboard, root, project_id, content, grid, aspect, look)
