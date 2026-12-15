from .audio_policy import registered_speaker_aliases
from .object_union import bind_object_registry, build_object_registry
from .scene_intent import prepare_authored_direction


def test_lettered_people_keep_independent_registry_and_speaker_bindings():
    source = "인물 A가 서 있다. 인물 B가 문을 연다.\nB: \"안녕\""
    registry = build_object_registry(source)
    people = [row for row in registry["objects"] if row["kind"] == "human"]
    assert [(row["id"], row["label"]) for row in people] == [
        ("requested_person_1", "인물 A"), ("requested_person_2", "인물 B"),
    ]
    scene = {"subjects": [{"id": "requested_person_1", "label": "인물 A", "kind": "human"},
                         {"id": "candidate_1", "label": "인물 B", "kind": "human"},
                         {"id": "requested_door", "label": "문", "kind": "prop"}]}
    bound, _ = bind_object_registry(scene, registry, source)
    assert bound["subjects"][1]["id"] == "requested_person_2"
    aliases = registered_speaker_aliases([
        {"character_id": row["id"], "label": row["label"]} for row in people
    ])
    assert aliases["A"] == {"requested_person_1"}
    assert aliases["B"] == {"requested_person_2"}


def test_source_repair_preserves_door_operator_and_camera_beats():
    source = (
        "## 씬 1. 만남\n인물 A가 창가에 서 있다. 인물 B가 조심스럽게 문을 열고 들어온다.\n"
        "## 씬 2. 대화\nA가 B를 바라본다.\n씬 연출:\nA의 얼굴 클로즈업. B의 손을 비추는 미디엄 샷.\n"
        "## 씬 3. 마무리\n둘이 함께 서 있다.\n씬 연출:\n두 인물의 풀 샷."
    )
    scene = {
        "subjects": [
            {"id": "a", "kind": "human", "label": "인물 A", "position": [2, 0, 0]},
            {"id": "b", "kind": "human", "label": "인물 B", "position": [0, 1, 0]},
            {"id": "door", "kind": "prop", "label": "문", "position": [0, 0, 0]},
        ],
        "beats": [
            {"card": card, "camera": {"framing": framing, "focus": focus}, "actions": []}
            for card, framing, focus in [(0, "wide", ["a", "b"]), (1, "close", ["a"]),
                                        (1, "medium", ["b"]), (2, "wide", ["a", "b"])]
        ],
        "requirements": [
            {"kind": "camera", "value": framing, "subjects": focus, "sourceQuote": quote, "beats": [card]}
            for card, framing, focus, quote in [
                (1, "close", ["a"], "A의 얼굴 클로즈업"),
                (1, "medium", ["b"], "B의 손을 비추는 미디엄 샷"),
                (2, "wide", ["a", "b"], "두 인물의 풀 샷"),
            ]
        ],
    }
    scene["beats"][0]["actions"].append({
        "subject": "door", "action": "open_door", "target": "door", "position": [0, 0, 0], "yaw": 0,
    })
    result, _ = prepare_authored_direction(scene, source)
    assert [beat["card"] for beat in result["beats"]] == [0, 1, 1, 2]
    assert [beat["camera"]["framing"] for beat in result["beats"]] == ["wide", "close", "medium", "wide"]
    assert [row["beats"] for row in result["requirements"]] == [[1], [2], [3]]
    action = result["beats"][0]["actions"][0]
    assert (action["subject"], action["target"], action["position"]) == ("b", "door", [0, 1, 0])

def test_standing_by_window_reuses_floor_without_overriding_explicit_elevation():
    from .scene_correction import correct_scene

    actor = {"id": "a", "kind": "human", "label": "인물 A", "position": [2, 0, 3],
             "size": [1, 1, 1], "yaw": 0, "initialState": {"posture": "standing"}}
    design = {"subjects": [actor], "tracks": []}
    repaired, _ = correct_scene(design, request="인물 A는 창가에 서 있다.")
    assert repaired["subjects"][0]["position"] == [2, 0, 0]
    suspended, _ = correct_scene(design, request="인물 A는 창가에서 공중에 떠 있다.")
    assert suspended["subjects"][0]["position"] == [2, 0, 3]
