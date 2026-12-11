from .resources.scene_animals import animal_geometry, animal_gait


def test_species_have_distinct_blocking_shapes():
    cat = animal_geometry("quadruped", "고양이")
    horse = animal_geometry("quadruped", "horse")
    elephant = animal_geometry("quadruped", "코끼리")
    assert cat["body"] != horse["body"]
    assert horse["nose"] != elephant["nose"]
    assert "mane" in horse and "mane" not in cat
    duck = animal_geometry("bird", "오리")
    assert {name for name in duck if name.endswith("_leg")} == {"L_leg", "R_leg"}
    assert {"L_wing", "R_wing", "nose"} <= duck.keys()


def test_gait_separates_ground_and_air_motion():
    assert animal_gait("quadruped", "L_front_leg", "walk", .1) != animal_gait(
        "quadruped", "R_front_leg", "walk", .1)
    assert animal_gait("bird", "L_wing", "fly", .1) == -animal_gait("bird", "R_wing", "fly", .1)
    assert animal_gait("bird", "L_wing", "walk", .1) == 0
    assert animal_gait("bird", "L_leg", "fly", .1) == 0
