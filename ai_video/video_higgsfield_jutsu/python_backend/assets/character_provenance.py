"""Track character designs made from source photos across image copies and imports."""

from uuid import UUID

from PIL.PngImagePlugin import PngInfo


PHOTO_REFERENCE_CHARACTER_ID = "sourcePhotoCharacterAssetId"
PHOTO_REFERENCE_CHARACTER_WARNING = (
    "실제 인물 사진을 등록해 만든 캐릭터는 영상 한 편에 한 명만 사용할 수 있습니다. "
    "두 명 이상의 실제 인물을 등록할 수 없습니다."
)


def character_png_metadata(asset_id: UUID) -> PngInfo:
    metadata = PngInfo()
    metadata.add_text(PHOTO_REFERENCE_CHARACTER_ID, str(asset_id))
    return metadata


def photo_reference_character_id(metadata) -> str | None:
    value = metadata.get(PHOTO_REFERENCE_CHARACTER_ID)
    if isinstance(value, str) and len(value) == 36:
        try:
            return str(UUID(value))
        except ValueError:
            pass
    return None
