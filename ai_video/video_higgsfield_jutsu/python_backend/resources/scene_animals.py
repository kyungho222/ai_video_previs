"""Lightweight animal silhouettes and local poses for Blender blocking."""

import math
import re


# Body width/length/depth, shoulder height, muzzle length, ear height, tail length.
_QUADRUPED_PROFILES = (
    (r"개|강아지|반려견|dog|puppy", (.42, .82, .36, .55, .27, .20, .38)),
    (r"고양이|반려묘|cat|kitten", (.34, .77, .30, .47, .12, .15, .62)),
    (r"말|망아지|horse|pony", (.40, .87, .39, .67, .35, .13, .38)),
    (r"사슴|deer", (.34, .80, .32, .68, .23, .16, .14)),
    (r"소|송아지|cow|cattle|calf", (.56, .93, .46, .61, .24, .11, .37)),
    (r"양|sheep|lamb", (.52, .77, .43, .51, .15, .10, .14)),
    (r"돼지|pig|hog", (.51, .85, .42, .41, .23, .15, .12)),
    (r"토끼|rabbit|hare|bunny", (.41, .68, .38, .38, .11, .40, .12)),
    (r"곰|bear", (.55, .83, .49, .58, .18, .10, .10)),
    (r"코끼리|elephant", (.61, .89, .52, .63, .22, .29, .28)),
)


_QUADRUPED_REFERENCE_HEIGHTS = (.70, .43, 1.82, 1.43, 1.63, .80, .67, .43, 1.22, 2.88)


def _quadruped_species(label):
    name = label.strip().casefold().replace("_", " ").replace("-", " ")
    return next((i for i, (pattern, _) in enumerate(_QUADRUPED_PROFILES)
                 if re.search(r"(?:^|\s)(?:" + pattern + r")(?=$|\s|\d|[이가은는])", name)), None)


def animal_reference_height(kind, label):
    species = _quadruped_species(label) if kind == 'quadruped' else None
    return _QUADRUPED_REFERENCE_HEIGHTS[species] if species is not None else None


def animal_geometry(kind, label):
    """Return named primitives facing local +Y, with legs based at Z=0."""
    name = label.strip().casefold().replace("_", " ").replace("-", " ")
    if kind == "bird":
        duck = bool(re.search(r"오리|\bduck\b", name))
        chicken = bool(re.search(r"닭|병아리|\b(?:chicken|hen|rooster)\b", name))
        eagle = bool(re.search(r"독수리|\beagle\b", name))
        body_z = .38 if duck else .49
        head_z = .72 if duck else .82
        parts = {
            "body": ((0, 0, body_z), (.43, .69, .37)),
            "neck": ((0, .20, (head_z + body_z) / 2), (.19, .22, head_z - body_z)),
            "head": ((0, .25, head_z), (.23, .25, .22)),
            "nose": ((0, .40, head_z - .02), (.17 if duck else .10, .24 if duck else .14, .07)),
            "tail": ((0, -.35, body_z + .12), (.27, .38, .12)),
        }
        if chicken:
            parts["comb"] = ((0, .25, head_z + .12), (.08, .18, .15))
        span = .69 if eagle else .44
        for side, sign in (("L", -1), ("R", 1)):
            parts[side + "_leg"] = ((sign * .11, 0, body_z / 2), (.08, .10, body_z))
            parts[side + "_wing"] = ((sign * (.13 + span / 2), -.04, body_z + .05), (span, .37, .10))
        return parts

    # Korean labels may carry a role index or a case particle.
    species = _quadruped_species(label) or 0
    width, length, depth, shoulder, muzzle, ears, tail = _QUADRUPED_PROFILES[species][1]
    head_y = length * .45
    head_z = shoulder + depth * (.80 if species in (2, 3) else .55)
    parts = {
        "body": ((0, 0, shoulder), (width, length, depth)),
        "neck": ((0, length * .31, (shoulder + head_z) / 2), (width * .52, .27, head_z - shoulder + .14)),
        "head": ((0, head_y, head_z), (width * .68, .29, .27)),
        "nose": ((0, head_y + .14, head_z - .035), (width * .43, muzzle, .13)),
        "tail": ((0, -(length + tail) * .47, shoulder + depth * .10), (.08, tail, .09)),
    }
    if species == 2:
        parts["mane"] = ((0, head_y - .14, head_z - .07), (.13, .23, .36))
    if species == 9:
        parts["trunk"] = ((0, head_y + .24, head_z - .22), (.12, .16, .43))
    for side, sign in (("L", -1), ("R", 1)):
        ear_width = .24 if species == 9 else .09
        parts[side + "_ear"] = ((sign * width * .30, head_y, head_z + .10), (ear_width, .11, ears))
        if species == 3:
            parts[side + "_antler"] = ((sign * .13, head_y - .03, head_z + .25), (.08, .11, .36))
        for leg, direction in (("front", 1), ("back", -1)):
            leg_length = shoulder - depth * .13
            leg_width = .17 if species in (8, 9) else .10
            parts[f"{side}_{leg}_leg"] = ((sign * width * .34, direction * length * .30, leg_length / 2),
                                          (leg_width, leg_width * 1.15, leg_length))
    return parts


def animal_gait(kind, part, action, seconds):
    if kind == "bird" and part.endswith("_wing") and action == "fly":
        return (1 if part.startswith("L") else -1) * .68 * math.sin(seconds * 18)
    if not part.endswith("_leg") or action not in ("walk", "run"):
        return 0.
    run = action == "run"
    phase = (math.pi if part.startswith("R") else 0.) + (math.pi / 2 if "_back_" in part else 0.)
    return (.62 if run else .34) * math.sin(seconds * (15 if run else 8) + phase)
