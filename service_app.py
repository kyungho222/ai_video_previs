"""Standalone video generation and Python previs service (no chat app/Node)."""

import logging
import os
from pathlib import Path
import re
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware


load_dotenv(override=False)


ROOT = Path(__file__).resolve().parent


FEATURE_ROOT = ROOT / "ai_video/video_higgsfield_jutsu"


class ChatPollingAccessFilter(logging.Filter):
    status_paths = re.compile(
        r"/(?:AI_video/jutsu/)?api/(?:video/)?jobs/"
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
        r"|/AI_video/jobs/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
        r"|/(?:AI_video/jutsu/)?api/usage-history",
        re.IGNORECASE,
    )

    media_paths = re.compile(
        r"/(?:AI_video/jutsu/)?api/(?:jobs/[^/]+/media/[0-9]+"
        r"|video/jobs/[^/]+/(?:video|guides/[0-9]+|scenario-snapshots/[0-9]+))"
        r"|/AI_video/jobs/[^/]+/media/[0-9]+"
    )
    history_delete_path = re.compile(
        r"/(?:AI_video/jutsu/)?api/usage-history/(?P<job_id>[^/]+)"
    )

    def filter(self, record):
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        _, method, target, _, status = args
        if not isinstance(target, str):
            return True
        path = target.partition("?")[0]
        # OAuth callback queries contain one-time credentials, including on aliases.
        if path.rstrip('/').endswith('/api/jutsu/callback'):
            record.args = (args[0], method, path, args[3], status)
        if method == "GET":
            if status in (200, 204) and self.status_paths.fullmatch(path):
                return False
            if status in (200, 206) and self.media_paths.fullmatch(path):
                return False
        if method == "DELETE" and status == 200 and self.history_delete_path.fullmatch(path):
            return False
        return True


chat_polling_access_filter = ChatPollingAccessFilter()


def create_app(*, video_router=None, python_client=None, agent=None, previs_root=None, repositories=None):
    logging.getLogger("uvicorn.access").addFilter(chat_polling_access_filter)
    from ai_video.video_higgsfield_jutsu.python_backend.api.router import include_api_aliases
    from ai_video.video_higgsfield_jutsu.python_backend.api.console.router import create_console_router
    # Import only the generated generation router, never the full chat/video app.
    from ai_video.video_higgsfield_jutsu.python_backend.app import (
        create_api_router,
        DEFAULT_CORS_ORIGIN_REGEX,
        DEFAULT_CORS_ORIGINS,
        CONSOLE_ASSETS,
    )

    app = FastAPI(title="AI Video Previs")
    origins = [
        value.strip()
        for value in os.getenv(
            "CORS_ORIGINS",
            "http://127.0.0.1:9000,http://localhost:9000,http://127.0.0.1:4180,http://localhost:4180,https://dev.han.kr,https://php8.han.kr",
        ).split(",")
        if value.strip()
    ]
    origins = list(dict.fromkeys([*DEFAULT_CORS_ORIGINS, *origins]))
    origin_regex = (
        "(?:"
        + DEFAULT_CORS_ORIGIN_REGEX
        + ")|(?:"
        + os.getenv("CORS_ORIGIN_REGEX", DEFAULT_CORS_ORIGIN_REGEX)
        + ")"
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_origin_regex=origin_regex,
        allow_headers=["Content-Type", "Range", "sessionId"],
        expose_headers=["Content-Range", "Accept-Ranges", "Content-Disposition"],
    )

    previs = create_api_router(
        root=previs_root or FEATURE_ROOT, python_client=python_client, agent=agent, repositories=repositories
    )
    app.include_router(previs)
    include_api_aliases(app, previs)
    app.include_router(create_console_router(FEATURE_ROOT / "public"))


    return app
