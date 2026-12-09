"""Independent Wan voice and soundtrack settings."""

from ..audio_policy import generated_audio_rule


def wan_audio_options(body, previous, *, has_music):
    voice = body.get("voiceEnabled", previous.get("voiceEnabled", True))
    music = body.get("musicEnabled", previous.get("musicEnabled", previous.get("audioMode") == "bgm"))
    if type(voice) is not bool or type(music) is not bool:
        raise ValueError("voiceEnabled와 musicEnabled는 true 또는 false로 지정하세요.")
    if music and not has_music:
        raise ValueError("Music을 켜려면 배경에 사용할 음원을 첨부하세요.")
    return {"voiceEnabled": voice, "musicEnabled": music}


def music_drives_lip_sync(options):
    return options.get("voiceEnabled") is False and options.get("musicEnabled") is True


def video_audio_rule(provider, options):
    if provider != "wan" or "voiceEnabled" not in options:
        return generated_audio_rule(options.get("audioMode"), options["prompt"])
    if music_drives_lip_sync(options):
        return (
            "Audio priority: Disable audible generated voices. When Audio 1 is supplied, match the visible "
            "performers' lip movements to its vocals and preserve its timing. The supplied soundtrack is "
            "added after generation. Any dialogue directions are visual only in this mode."
        )
    if not options["voiceEnabled"]:
        return "Audio: keep the video silent. Perform written dialogue as visual action only."
    return (
        "Audio: generate only assigned character voices and explicitly requested ambience or effects. "
        "Do not generate background music, instrumental accompaniment, or a soundtrack."
    )
