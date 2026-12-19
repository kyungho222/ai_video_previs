"""Independent Wan voice and soundtrack settings."""

import re

from ..audio.audio_policy import generated_audio_rule, is_music_performance
from ..scenario.sections import mask_dialogue
from .policy import WAN_ASSIGNED_VOICE_AUDIO

VOICE_TIMBRE_REFERENCE = (
    "Audio 1 guides only the assigned speaker's timbre and vocal texture. "
    "Deliver the scripted words and timing. Never copy the sample's words or background sound."
)

_FULL_VIDEO_SILENCE = re.compile(
    r'(?:영상\s*전체|전체\s*(?:영상|구간)|전\s*구간|처음부터\s*끝까지)[^\n.!?]{0,24}'
    r'(?:완전\s*)?무음|(?:완전\s*무음|(?:오디오|소리)\s*(?:없이|없음))\s*(?:[.!?]|$)'
    r'|\b(?:completely silent|no audio|no sound at all|silent throughout)\b', re.I,
)


def wan_audio_control(options, metadata):
    """Keep native ambience unless audio is disabled or full silence is requested."""
    if options.get("voiceClips"):
        return "voice_master"
    if options.get("voiceEnabled") is False:
        return "audio_disabled"
    direction = metadata.get("deliveryDirection") or {}
    verification = metadata.get("voiceContractValidation") or {}
    vocal = metadata.get("vocalOverlap") or {}
    windows = direction.get("dialogueAudioWindows")
    if (direction.get("timingMode") != "event" or verification.get("status") != "passed"
            or direction.get("diagnostics", {}).get("scenePlanSpeech") != "cues_only"
            or windows != [] or vocal.get("unresolved") or vocal.get("performances")):
        return "native_audio"
    scenario = options.get("scenarioDirection") or {}
    story = mask_dialogue("\n".join(filter(None, (
        options.get("prompt"), options.get("scenePrompt"), scenario.get("summary"),
        *(scene.get(field) for scene in scenario.get("scenes", ()) for field in ("prompt", "direction")),
    ))))
    if (options.get("musicEnabled") or options.get("audioAssets") or options.get("audioMode") in ("bgm", "voice_reference")
            or is_music_performance(story)):
        return "native_audio"
    return "silent" if _FULL_VIDEO_SILENCE.search(story) else "native_audio"


def wan_generates_audio(control, windows=None, *, start=0, end=None):
    if control in ("voice_master", "audio_disabled", "silent"):
        return False
    if control == "dialogue_windows" and windows is not None and end is not None:
        return any(left < end and start < right for left, right in windows)
    return True


def wan_audio_options(body, previous, *, has_music, prompt=''):
    performance_audio = has_music and is_music_performance(prompt)
    voice = body.get("voiceEnabled", previous.get("voiceEnabled", True))
    music = body.get("musicEnabled", previous.get(
        "musicEnabled", previous.get("audioMode") == "bgm" or performance_audio))
    if type(voice) is not bool or type(music) is not bool:
        raise ValueError("voiceEnabled와 musicEnabled는 true 또는 false로 지정하세요.")
    if music and not has_music:
        raise ValueError("Music을 켜려면 배경에 사용할 음원을 첨부하세요.")
    return {"voiceEnabled": voice and not (music and performance_audio), "musicEnabled": music}


def music_drives_lip_sync(options):
    return options.get("voiceEnabled") is False and options.get("musicEnabled") is True


def video_audio_rule(provider, options):
    if provider != "wan" or "voiceEnabled" not in options:
        return generated_audio_rule(options.get("audioMode"), options["prompt"])
    if options.get("voiceClips") or music_drives_lip_sync(options):
        return (
            "Audio priority: Audio 1 is the source for lip sync; preserve its language and exact timing. "
            "Sync each visible performer only to their own vocal part, matching phoneme shapes, syllable onsets, "
            "sustained notes and pauses. Keep the lips of silent performers naturally at rest. On instrumental "
            "or silent intervals, add no speech or lip sync. The rendered video is silent; the same soundtrack "
            "is added afterward. Treat all dialogue and lyrics in the prompt as visual timing notes only."
        )
    if not options["voiceEnabled"]:
        return "Audio: keep the video silent. Perform written dialogue as visual action only."
    if options.get("audioMode") != "bgm" and is_music_performance(options.get("prompt")):
        return (
            "Music video audio: Default to natural Korean for sung and rapped words. Honor explicit user "
            "language instructions for the relevant vocal parts and preserve supplied lyrics verbatim. "
            "When music is requested, use contemporary Korean K-pop styling by default, including "
            "instrumental and melody-only tracks; honor any explicit musical style. "
            "Generate accompaniment only when requested. Align each visible performer's lip movements "
            "to their own actual vocals, following syllable onsets, sustained notes and pauses. "
            "Keep instrumental and melody-only sections free of singing, vocal ad-libs and speech. "
            "Keep mouths at rest during those sections. Add no unrequested dialogue or narration."
        )
    return WAN_ASSIGNED_VOICE_AUDIO
