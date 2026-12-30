"""Shared Korean wording for generated blocking and source-backed action extraction."""

import re

from .sections import mask_dialogue


# Each row gives a canonical generated expression and its contextual recognition pattern.
# Objects are included where a verb alone would identify multiple different actions.
BLOCKING_WORDS = (
    ("sit", "앉는다", r"앉(?:는다|으며|았다가|아\s+)|착석(?:한다|하고|하며)|(?:의자|소파|자리에)[^.!?\n]{0,14}걸터앉(?:는다|으며)",
     ("sit",)),
    ("bow", "목례한다",
     r"목례(?:를\s*)?(?:한다|하며|하고)|(?:허리|상체)(?:를|을)\s*(?:가볍게\s*)?숙여\s*인사(?:한다|하며|하고)"
     r"|(?:허리|상체|고개)(?:와\s*(?:고개|상체))?(?:를|을)\s*(?:[가-힣]+\s+){0,4}숙(?:여|인다|이며|이고)",
     ("bow", "bend")),
    ("stand_up", "일어선다",
     r"일어(?:선다|서며|서고)|(?:자리|의자|소파|침대|바닥)(?:에서|로부터)[^.!?\n]{0,18}일어(?:난다|나며|나고)"
     r"|몸을\s*일으킨다|(?:몸|허리|상체)(?:을|를)\s*(?:바로|다시|곧게)\s*펴(?:서|며|고|다|는)"
     r"|(?:선|직립|똑바로\s*선)\s*자세(?:로|에)\s*(?:되)?돌아(?:온다|간다|오며|가며)",
     ("stand_up",)),
    ("lie_down", "눕는다", r"눕(?:는다|고|다가)|누워(?:서|\s*있는다)|몸을\s*(?:뒤로\s*)?뉘(?:인다|며)",
     ("lie_down",)),
    ("stop", "걸음을 멈춘다", r"(?:걸음|발걸음|걷기|달리기)(?:을|를)?\s*(?:딱\s*)?멈(?:춘다|추며|추고|춰)|멈춰\s*선다",
     ("idle",)),
    ("raise_hand", "손을 들어 올린다", r"(?:양손|오른손|왼손|손|양팔|오른팔|왼팔|팔)(?:을|를)\s*(?:치켜든다|들어\s*올린다|높이\s*든다|들어\s*올리며)",
     ("raise_hand", "arms_up")),
    ("lower_hand", "손을 내린다", r"(?:양손|오른손|왼손|손|양팔|오른팔|왼팔|팔)(?:을|를)\s*(?:천천히\s*)?(?:내린다|내려놓는다|내리며)",
     ("lower_arms",)),
    ("turn_head", "고개를 돌린다", r"(?:고개|머리)(?:를|을)\s*(?:[가-힣]+\s+){0,2}돌(?:린다|리며|리고|려)",
     ("turn", "avert_gaze", "look_around")),
    ("turn_body", "몸을 돌린다", r"(?:몸을|몸통을)\s*(?:[가-힣]+\s+){0,2}돌(?:린다|리며|리고|려)|뒤돌아\s*선다",
     ("turn",)),
    ("look", "바라본다", r"바라(?:본다|보며|보고)|응시(?:한다|하며|하고)",
     ("look_forward", "turn", "look_around", "listen")),
    ("open_door", "문을 연다", r"(?:출입문|현관문|미닫이문|문)(?:을|를)\s*(?:활짝\s*)?(?:연다|열어\s*젖힌다|열고|열며)",
     ("open_door", "open_slide")),
    ("close_door", "문을 닫는다", r"(?:출입문|현관문|미닫이문|문)(?:을|를)\s*(?:조용히\s*)?(?:닫는다|닫으며|닫고)",
     ("close_door", "close_slide")),
    ("kick", "공을 찬다", r"(?:축구공|공)(?:을|를)\s*(?:발로\s*)?(?:찬다|차며|차고|걷어찬다|걷어차고)",
     ("kick", "kick_left")),
    ("write", "글을 쓴다", r"(?:글|문장|편지|글씨)(?:을|를)\s*(?:쓴다|쓰며|쓰고|적는다|적고|기록한다)",
     ("write", "type_keyboard")),
)

ACTION_WORDING = (
    "Start each required blocking direction with '행동:' and use the registered Korean wording for that action. "
    "Use the same verb when an action continues across cards. Use '걷는다' for walking, '달려간다' "
    "for travel by running with a visible destination, '점프한다' for a jump, and '손을 흔든다' for a wave. "
    "Prefer these exact predicates for other supported actions: "
    + ", ".join(row[1] for row in BLOCKING_WORDS)
    + ". Keep the explicit actor, target, timing and manner. Distinguish physical body or prop changes "
    "from figurative uses. For any other required action use a literal verb and preserve it. Keep "
    "user-authored speech and onscreen text verbatim."
)

_ACTION_LINE = re.compile(r"^\s*(?:[-*+]\s*)?(?:행동 및 상황|행동|상황)\s*[:：]", re.M)
_EXACT_VARIANTS = (
    (r"(?<![가-힣])착석한다(?=$|[\s,.!?])", "앉는다"),
    (r"몸을\s*일으킨다(?=$|[\s,.!?])", "일어선다"),
    (r"몸을\s*뉘인다(?=$|[\s,.!?])", "눕는다"),
    (r"(?:발걸음|걸음)을\s*멈춰\s*선다(?=$|[\s,.!?])", "걸음을 멈춘다"),
    (r"((?:양손|오른손|왼손|손|양팔|팔)(?:을|를)\s*)치켜든다(?=$|[\s,.!?])", r"\1들어 올린다"),
    (r"((?:문|출입문|현관문)(?:을|를)\s*)열어\s*젖힌다(?=$|[\s,.!?])", r"\1활짝 연다"),
)


def normalize_generated_action_words(prompt):
    """Canonicalize clear variants in generated action lines without editing quotes."""
    output = []
    for line in prompt.splitlines(keepends=True):
        if not _ACTION_LINE.match(line):
            output.append(line)
            continue
        masked = mask_dialogue(line)
        edits = [(match.start(), match.end(), match.expand(replacement))
                 for pattern, replacement in _EXACT_VARIANTS for match in re.finditer(pattern, masked)]
        for start, end, replacement in sorted(edits, reverse=True):
            line = line[:start] + replacement + line[end:]
        output.append(line)
    return "".join(output)
