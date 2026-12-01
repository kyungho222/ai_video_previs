"""Console assets and origin defaults shared by app composition and API services."""
from ai_video.video_higgsfield_jutsu.python_backend.shared.paths import FEATURE_ROOT

DEFAULT_ROOT = FEATURE_ROOT
UUID = r"[a-f0-9-]{36}"
CONSOLE_ASSETS = (
    "api-client.js",
    "video-validation.js",
    "usage-history.js",
    "previs-console.js",
    "ai-exchanges.js",
    "ai-exchanges.css",
    "shortform.js",
    "wan-upload.html",
    "wan-upload.js",
    "wan-upload.css",
)
DEFAULT_CORS_ORIGINS = (
    "http://127.0.0.1:9000",
    "http://localhost:9000",
    "http://[::1]:9000",
    "http://127.0.0.1:4180",
    "http://localhost:4180",
)
DEFAULT_CORS_ORIGIN_REGEX = r"https://(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*han\.kr"
