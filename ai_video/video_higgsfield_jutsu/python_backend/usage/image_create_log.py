"""Shared persistence for an image completion paired with its usage row."""
from .usage_database import insert_log_row, lookup_member_name


def insert_image_creation(cursor, data, *, member_id):
    member = member_id or ""
    record = {**data, "mb_id": member, "mb_name": lookup_member_name(cursor, member) if member else ""}
    insert_log_row(cursor, "chatbot_img_create_log", record)
