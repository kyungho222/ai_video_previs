"""Readable facial and upper-body reactions for the declarative human proxy."""
import math as _scene_math

# Eye opening, brow lift and slope, mouth corner, width/opening, bend, shoulder lift, head pitch.
_EXPRESSION_POSES = {
    'neutral': (1,0,0,0,1,0,0,0,0),
    'smile': (.74,.003,.15,.023,1.17,.003,0,0,1),
    'laugh': (.42,.011,.20,.027,1.32,.048,-.11,.020,8),
    'sad': (.63,-.004,-.38,-.022,.84,.004,.11,-.019,-13),
    'cry': (.25,-.003,-.48,-.025,1.0,.024,.15,.020,-16),
    'angry': (.68,-.009,.50,-.008,1.03,.004,.10,.022,-5),
    'surprised': (1.64,.025,.05,.001,.76,.06,-.24,.038,12),
    'embarrassed': (.77,.003,-.22,.009,.78,.003,.08,.015,-8),
    'thoughtful': (.76,-.002,.28,-.005,.72,.002,.12,-.009,-14),
    'tense': (.87,.008,-.12,-.004,1.06,.006,-.035,.048,-2),
}


def _scene_expression_values(sample):
    weights=sample.get('expressionWeights',{})
    time=sample.get('expressionSeconds',0)
    values=[sum(w*_EXPRESSION_POSES[key][i] for key,w in weights.items())
            for i in range(9)] if weights else list(_EXPRESSION_POSES['neutral'])
    laugh=weights.get('laugh',0)*(.5+.5*_scene_math.sin(21*time))
    sob=weights.get('cry',0)*(.5+.5*_scene_math.sin(14*time))
    values[5]+=.021*laugh+.016*sob
    values[6]+=.045*sob-.038*laugh
    values[7]+=.030*sob+.027*laugh
    return values


def _scene_face_create(ident, head):
    face={}
    for side in ('L','R'):
        for name,color in (('Eye',(.9,.9,.86)),('Pupil',(.035,.038,.043)),('Brow',(.07,.055,.05)),('Lip',(.14,.047,.047))):
            key=side+name
            face[key]=_scene_primitive(ident+'_Face_'+key,'sphere',(0,0,0),(1,1,1),color,head)
    face['Mouth']=_scene_primitive(ident+'_Face_Mouth','sphere',(0,0,0),(1,1,1),(.08,.026,.026),head)
    from mathutils import Matrix
    # Cancel the proxy head's static primitive scale while retaining its animated transform.
    compensate=Matrix.Diagonal((*[1/v for v in head.scale],1.))
    for part in face.values():
        part.matrix_parent_inverse=compensate
    return face


def _scene_face_key(face,sample,values,frame):
    eye,brow,slope,corner,width,opening,*_=values
    weights=sample.get('expressionWeights',{})
    time=sample.get('expressionSeconds',0)
    look=0. if sample.get('gazeTarget') else (
        -.013*weights.get('thoughtful',0)+.015*weights.get('embarrassed',0)*_scene_math.sin(6*time))
    # Articulation belongs to the vocal channel. A visible reaction alone is silent.
    articulation=scene_vocal_opening(sample) if sample else 0.
    baseline=.006+opening
    opening+=articulation
    half=.045*width
    def key(name,position,size,tilt=0):
        obj=face[name]
        obj.location,obj.scale,obj.rotation_euler=position,size,(0,tilt,0)
        _pv_key(obj,frame)
    key('Mouth',(0,.115,-.075-opening*.23),(1.62*half,.014,.006+opening))
    face['Mouth']['vocalBaseline']=baseline
    face['Mouth'].keyframe_insert(data_path='["vocalBaseline"]',frame=frame)
    for side,sign in (('L',-1),('R',1)):
        x=sign*.052
        key(side+'Eye',(x,.116,.048),(.059,.023,.037*eye))
        key(side+'Pupil',(x+look,.13,.047-.005*weights.get('sad',0)),(.021,.012,.026*min(1.,eye)))
        key(side+'Brow',(x,.104,.084+brow),(.064,.018,.011),sign*-slope)
        height=corner+opening*.10
        key(side+'Lip',(sign*half/2,.123,-.076+height/2),
            (_scene_math.hypot(half,height)*1.12,.014,.010),-_scene_math.atan2(height,sign*half) % _scene_math.pi)


def _scene_expression_body(sample,pose,values):
    if sample['action'] not in ('idle','sit') or sample.get('gesture_action') or sample.get('heldHands') or sample.get('pairHands'):
        return
    bend,lift=values[6:8]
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
