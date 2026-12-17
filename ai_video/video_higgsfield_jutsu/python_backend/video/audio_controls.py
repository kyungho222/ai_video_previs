"""Independent Wan voice and soundtrack settings."""

import re

from ..audio.audio_policy import generated_audio_rule, is_music_performance
from ..scenario.sections import mask_dialogue
from .policy import WAN_ASSIGNED_VOICE_AUDIO

VOICE_TIMBRE_REFERENCE = (
    "Audio 1 guides only the assigned speaker's timbre and vocal texture. "
    "Deliver the scripted words and timing. Never copy the sample's words or background sound."
)

_AUTHORED_SOUND = re.compile(
    r'(?:(?:환경|효과)\s*음|배경\s*음(?:악)?|생활\s*소음|발소리|박수\s*소리|빗소리|웃음\s*소리|호흡음|'
    r'흐느낌|흐느끼|흐느낀|한숨|헐떡|허밍|콧노래|비언어적\s*(?:음성|발성)|'
    r'\b(?:ambience|ambient (?:audio|sound)|sound effects?|footsteps|sobbing|sighs?|gasps?|humming|wordless vocals?)\b)',
    re.I,
)
_SOUND_EXCLUDED = re.compile(r'^\s*(?:[은는을를도]\s*)?(?:없[이음는다]|제외|금지|끄|꺼|넣지\s*않)', re.I)
_UNBOUND_VOICE = re.compile(
    r'(?:말한다|대답한다|중얼거린다|속삭인다|외친다|노래한다|나레이션|내레이션|'
    r'\b(?:speaks?|says?|replies|whispers?|narration|sings?)\b)', re.I,
)


def wan_audio_control(options, metadata):
    """Select output control only from a verified contract and known sound intent."""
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
            or windows is None or vocal.get("unresolved") or vocal.get("performances")):
        return "native_audio"
    scenario = options.get("scenarioDirection") or {}
    story = mask_dialogue("\n".join(filter(None, (
        options.get("prompt"), options.get("scenePrompt"), scenario.get("summary"),
        *(scene.get(field) for scene in scenario.get("scenes", ()) for field in ("prompt", "direction")),
    ))))
    authored_sound = any(
        not _SOUND_EXCLUDED.match(story[match.end():])
        and not re.search(r'\b(?:no|without)\s+$', story[:match.start()], re.I)
        for match in _AUTHORED_SOUND.finditer(story)
    )
    if (options.get("musicEnabled") or options.get("audioAssets") or options.get("audioMode") in ("bgm", "voice_reference")
            or is_music_performance(story) or authored_sound):
        return "native_audio"
    if windows:
        from .event_delivery import dialogue_gaps

        return "dialogue_windows" if dialogue_gaps(windows, 0, options["duration"]) else "native_audio"
    return "native_audio" if _UNBOUND_VOICE.search(story) else "silent"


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
