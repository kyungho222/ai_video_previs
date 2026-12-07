"""Declared character-reference format shared by analysis and generation."""
SINGLE_CHARACTER_RULE = (
    'CHARACTER REFERENCE FORMAT: Each character asset image represents ONE person. '
    'Headless outfit front/back views and the frontal face portrait in that image are '
    'complementary references for that SAME person, never separate people. Keep the entire '
    'image together to identify one complete character. The assigned character asset defines appearance and clothing; scenario appearance applies only to roles without an asset. '
    'Do not split panels into identities or reproduce headless bodies, sheets or panels in the scene.'
)


def single_character_parts(assets):
    return [{'sourceIndex':i} for i in range(1,len(assets)+1)]
