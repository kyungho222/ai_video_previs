"""Storage paths for video jobs, including the pre-refactor layout."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class VideoJobPaths:
    root: Path
    job_id: str

    @property
    def folder(self):
        current = self.root / "runtime/video" / self.job_id
        legacy = self.root / "runtime/wan" / self.job_id
        return legacy if not current.exists() and legacy.is_dir() else current

    @property
    def result(self):
        folder = self.folder
        name = "wan.mp4" if folder.parent.name == "wan" else "result.mp4"
        return folder / name

    @property
    def guides(self):
        return self.folder / "guides"

    @property
    def exports(self):
        return self.folder / "exports"

    def work(self, options):
        folder = self.folder
        if folder.parent.name == "wan":
            return folder
        adapter = "wan"
        if options.get("provider") == "replicate_video":
            adapter = "hailuo" if options.get("model") == "minimax/h3" else "seedance"
        return folder / "work" / adapter
