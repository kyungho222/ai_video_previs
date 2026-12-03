"""Scenario wire schemas and output text normalization."""
import re


SCENARIO_FORMAT = {
    "type": "json_schema", "name": "shortform_scenario", "strict": True,
    "schema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "scenes": {
                "type": "array",
                "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {"title": {"type": "string"}, "prompt": {"type": "string"}},
                    "required": ["title", "prompt"],
                },
            },
        },
        "required": ["scenes"],
    },
}

OUTPUT_SETTING = re.compile(
    r"화면\s*비율\s*[:：]?\s*\d{1,2}\s*[:：]\s*\d{1,2}\b"
    r"|(?<=[,·;])\s*(?:16\s*[:：]\s*9|9\s*[:：]\s*16|1\s*[:：]\s*1|4\s*[:：]\s*3|3\s*[:：]\s*4)(?=\s*[,·;.!?]|\s*$)"
    r"|(?:영상\s*)?전체\s*(?:길이\s*)?[:：]?\s*\d+(?:\.\d+)?\s*(?:초|seconds?\b)"
    r"|(?<=[,·;])\s*\d+(?:\.\d+)?\s*(?:초|seconds?\b)(?=\s*[,·;.!?]|\s*$)",
    re.IGNORECASE,
)

def clean_scene_output(text, *, title=False):
    # Prompts include authored dialogue: never normalize its internal whitespace
    # or remove words that happen to resemble output settings.
    return " ".join(text.split()) if title else text.strip()

SCENARIO_REQUEST = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": ["title", "summary"],
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 120},
                    "summary": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "model": {"type": "string", "description": "Defaults to the configured chat model."},
                    "db_name": {"type": "string"},
                    "chatbotid": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                },
            },
        },
    },
}
