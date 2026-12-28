"""Shared persistence for an image completion paired with its usage row."""
from ai_video.korean_time import parse_as_kst
from .usage_database import insert_log_row, lookup_member_name


def insert_image_creation(cursor, data, *, member_id):
    member = member_id or ""
    record = {**data, "mb_id": member, "mb_name": lookup_member_name(cursor, member, data["chatbot_id"])}
    record["created_at"] = parse_as_kst(record["created_at"]).strftime("%Y-%m-%d %H:%M:%S")
    if "token" in record:
        # Some tenants still use the schema without the image token column.
        cursor.execute("SHOW COLUMNS FROM chatbot_img_create_log WHERE Field = %s", ("token",))
        if cursor.fetchone() is None:
            record.pop("token")
    insert_log_row(cursor, "chatbot_img_create_log", record)
    return cursor.lastrowid
