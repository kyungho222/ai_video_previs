"""Filesystem records for successful asset generations."""
import json
from datetime import datetime
from math import gcd
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from PIL import Image

from ai_video.korean_time import KST, now_kst, parse_as_kst
from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log_images import design_asset_upload_path
from .description import normalize_description


def asset_filename(job_id: str | UUID) -> str:
    return f"asset-{job_id}.png"


def asset_paths(directory: Path, job_id: str | UUID) -> tuple[Path, Path]:
    return directory / asset_filename(job_id), directory / f"{job_id}.png"


def job_id_from_path(path: Path) -> str:
    value = path.stem.removeprefix("asset-")
    if str(UUID(value)) != value:
        raise ValueError("Invalid asset filename")
    return value


def write_file(path: Path, contents: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        temporary_path = Path(stream.name)
    try:
        temporary_path.write_bytes(contents)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def save_history(
    path: Path, *, prompt: str, model: str, metadata: dict, work: dict, style: dict,
    description: str | None = None, public_url: str = "",
) -> dict:
    details = {
        "createdAt": now_kst().isoformat(),
        "jobId": job_id_from_path(path),
        "style": style,
        "prompt": prompt,
        "description": normalize_description(description),
        "model": model,
        "metadata": metadata,
        "work": work,
        **({"publicUrl": public_url} if public_url else {}),
    }
    write_file(path.with_suffix(".json"), json.dumps(details, ensure_ascii=False).encode("utf-8"))
    return details


def list_history(root: Path, kinds, offset: int, limit: int) -> tuple[list[dict], int | None]:
    by_job = {}
    for kind in kinds:
        for path in (root / kind).glob("*.png"):
            try:
                job_id = job_id_from_path(path)
                if not path.is_file():
                    continue
                stats = path.stat()
            except (ValueError, OSError):
                continue
            key = kind, job_id
            if key not in by_job or path.name == asset_filename(job_id):
                by_job[key] = stats.st_mtime, kind, path, stats.st_size, job_id
    images = sorted(by_job.values(), key=lambda row: (row[0], row[1], row[4]), reverse=True)

    records = []
    index = offset
    while index < len(images) and len(records) < limit:
        modified, kind, path, file_size, job_id = images[index]
        index += 1
        try:
            details = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            if not isinstance(details, dict) or not isinstance(details.get("metadata"), dict):
                raise ValueError("Invalid asset history")
        except (ValueError, OSError):
            try:
                with Image.open(path) as image:
                    width, height = image.size
                    if image.format != "PNG":
                        continue
            except (ValueError, OSError, Image.DecompressionBombError):
                continue
            divisor = gcd(width, height)
            aspect_ratio = "16:9" if abs((width / height) / (16 / 9) - 1) < 0.005 else f"{width // divisor}:{height // divisor}"
            details = {
                "createdAt": datetime.fromtimestamp(modified, KST).isoformat(),
                "prompt": None,
                "model": None,
                "metadata": {"width": width, "height": height, "aspectRatio": aspect_ratio, "format": "PNG"},
            }

        try:
            created_at = parse_as_kst(details.get("createdAt")).isoformat()
        except (TypeError, ValueError):
            created_at = datetime.fromtimestamp(modified, KST).isoformat()
        records.append({
            "id": job_id,
            "jobId": job_id,
            "style": details.get("style"),
            "kind": kind,
            "filename": path.name,
            "downloadFilename": asset_filename(job_id),
            "createdAt": created_at,
            "prompt": details.get("prompt"),
            "description": normalize_description(details.get("description")),
            "model": details.get("model"),
            "metadata": {**details["metadata"], "fileSizeBytes": file_size},
            "work": details.get("work"),
            **({"publicUrl": details["publicUrl"]} if details.get("publicUrl") else {}),
        })
    return records, index if index < len(images) else None


def delete_history(root: Path, entries, *, config=None) -> tuple[list[dict], list[dict]]:
    deleted, failed = [], []
    for kind, asset_id in dict.fromkeys(entries):
        record = {"kind": kind, "id": str(asset_id)}
        directory = root / kind
        try:
            if directory.resolve().parent != root:
                raise OSError("Asset directory is outside the output root")
            for path in asset_paths(directory, asset_id):
                sidecar = path.with_suffix(".json")
                if config and config.get("PREVIS_STORAGE_MODE") == "server":
                    try:
                        details = json.loads(sidecar.read_text(encoding="utf-8"))
                    except (FileNotFoundError, ValueError):
                        details = None
                    if isinstance(details, dict) and details.get("publicUrl"):
                        work = details.get("work") or {}
                        target, url = design_asset_upload_path(
                            config, work.get("db_name"), work.get("chatbotid"), str(asset_id),
                        )
                        if url != details["publicUrl"]:
                            raise ValueError("Asset upload URL does not match its saved location")
                        target.unlink(missing_ok=True)
                path.unlink(missing_ok=True)
                sidecar.unlink(missing_ok=True)
        except (OSError, ValueError):
            failed.append(record)
        else:
            deleted.append(record)
    return deleted, failed
