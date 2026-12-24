"""Body and head reactions for the declarative human proxy."""
import math as _scene_math

# Torso bend, shoulder lift, and head pitch.
_EXPRESSION_POSES = {
    'neutral': (0, 0, 0),
    'smile': (0, 0, 1),
    'laugh': (-.11, .020, 8),
    'sad': (.11, -.019, -13),
    'cry': (.15, .020, -16),
    'angry': (.10, .022, -5),
    'surprised': (-.24, .038, 12),
    'embarrassed': (.08, .015, -8),
    'thoughtful': (.12, -.009, -14),
    'tense': (-.035, .048, -2),
}


def _scene_expression_values(sample):
    weights = sample.get('expressionWeights', {})
    time = sample.get('expressionSeconds', 0)
    bend, lift, pitch = (sum(w * _EXPRESSION_POSES[key][i] for key, w in weights.items()) for i in range(3))
    laugh = weights.get('laugh', 0) * (.5 + .5 * _scene_math.sin(21 * time))
    sob = weights.get('cry', 0) * (.5 + .5 * _scene_math.sin(14 * time))
    return bend + .045 * sob - .038 * laugh, lift + .030 * sob + .027 * laugh, pitch


def _scene_expression_body(sample, pose, bend, lift):
    if sample['action'] not in ('idle','sit') or sample.get('gesture_action') or sample.get('heldHands') or sample.get('pairHands'):
        return
    pose['bow']+=bend
    origin=.93-pose['crouch']
    sn,cs=_scene_math.sin(bend),_scene_math.cos(bend)
    weights=sample.get('expressionWeights',{})
    tension=weights.get('tense',0)
    unease=weights.get('embarrassed',0)
    elapsed=sample.get('expressionSeconds',0)
    for side,sign in (('L',-1),('R',1)):
        for part in ('Shoulder','Hand'):
            x,y,z=pose['joints'][side+'_'+part]
            y,z=y*cs+(z-origin)*sn,origin+(z-origin)*cs-y*sn
            if part=='Shoulder':
                z+=lift
            else:
                y+=tension*(.10+.021*_scene_math.sin(12*elapsed+sign))
                z+=tension*.13
                if side=='R':
                    y+=unease*.14
                    z+=unease*(.10+.055*_scene_math.sin(8*elapsed))
                    x-=unease*.055
            pose['joints'][side+'_'+part]=[x,y,z]
