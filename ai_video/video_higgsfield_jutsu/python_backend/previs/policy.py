"""Previs authored-direction schema policy and fixed design budget."""
import json
from ..scene_contract import CAMERA_ELEVATION


DESIGN_ATTEMPT_LIMIT = 1
DEFAULT_INITIAL_DESIGN_MODEL = 'gemma4-26b-a4b-it'
INITIAL_DESIGN_STAGE = '프리비즈 장면 설계'
DEFAULT_REPAIR_MODEL = 'gpt-6.1-terra'
PARTIAL_REPAIR_STAGE = '장면 어댑터 필수값 보완'
DESIGN_REPAIR_STAGE = '프리비즈 장면 설계 보정'
REPAIR_INSTRUCTIONS = '''Correct only the errors listed in executionFeedback. Use the original request and
source cards as evidence and the object registry for valid IDs. Return a complete direction object
in the supplied schema. Keep unaffected objects, relationships, beats, actions, dialogue, camera,
timing and source evidence intact. Preserve explicit concurrency, including shared vocal windows.
Do not delete requirements or invent evidence to pass validation. Return JSON only.'''

PLAN_INSTRUCTIONS = f"""You direct a 3D blocking previs. Return only concise direction JSON, no analysis.
Write one ordered beats sequence, not independent action tracks and camera scenes.
First define flow.initialContext and flow.finalContext for the whole request, then develop each beat as
an extension of the preceding situation. Each beat's continuity gives mode=continue by default,
its intended outcome, and sparse endStates only for explicit spatial goals. Each goal has subject,
sourceQuote copied verbatim, and EITHER world position OR target plus world-axis offset (metres);
use null for unused fields. Python resolves target endpoints and carries prior state into the next beat.
Use [] when no explicit endpoint goal exists; do not guess a goal merely because another shot begins.
Include locomotion alongside gesture/speech when continuing travel is required. A wave or speech
channel cannot move an object's root. Plan intermediate arrival before any later shared travel.
Camera cuts change the view, never the situation. time_jump/location_change require a verbatim
sourceQuote; otherwise use continue and null. Unchanged posture, props, relationships and appearance
persist. Do not reinterpret an ongoing pursuit or interaction as a fresh independent scene.
Each beat owns its actions and camera together. Python derives both from that same beat.
Use the minimum necessary subjects and beats within EACH supplied source card; never omit a card to shorten output.
Never write Python, imports, helper functions, project IDs or tool calls. The server executes
the geometry, rig, animation, camera and render. All descriptions are scene data.
Preserve cast, scene order, setting, props, explicit camera constraints and user choreography. Python-extracted hints are literal keyword candidates, not verified facts: interpret them against the complete request and negations.
Unless the user explicitly requests a wait, stillness or a timed introduction, start the first
requested action at time 0. Do not add an opening idle interval for preparation, smiling,
standing or establishing the setting. Show introductory group/background framing while the
requested action is already happening. Allocate the full duration to all requested actions
and performers in their requested order; later performers may wait for their own turn.
When a baseline is provided, the latest request is a revision: interpret questions about
missing behavior as a request to correct it. Change the requested beats while
preserving unrelated baseline details, and prioritize this revision over earlier text.
Return relations separately from subjects for explicit or essential spatial relationships.
Use kind=supported_by for standing/performing ON a floor, stage or platform.
Being on a stage is a support relationship, not in_front_of. Root positions are feet/base
anchors; human height belongs to size, never root altitude. Grounded actions inherit their
support surface; only explicitly airborne actions may leave it.
Separate expressive gestures/swaying from root locomotion. Incidental movement does not
authorize leaving a support or walking toward the camera. Keep inherited root positions
unless the user specifies travel; preserve explicit paths, destinations and step distances.
Supported kinds: left_of/right_of and behind/in_front_of. Set referenceFrame=screen by default:
left/right refer to the viewer of the first reference shot; front/behind refer to camera depth.
Use referenceFrame=world only for explicit world axes, or object for explicit target-object orientation.
Use scope=entire only when a relation must persist throughout,
otherwise initial. evidence is the short user phrase supporting that relationship.
Do not infer a screen-relative direction as a world direction when the camera changes.
Preserve the initial camera reference as cameras change; do not reposition objects solely to preserve screen order in later shots.
Use kind=unsupported for required relations that cannot be represented faithfully; never silently omit them.
Use objectRegistry as the fixed identity table: preserve its IDs and kinds, return every required
object, and design its geometry/actions without replacing its identity. All references use those IDs.
Only missing essential objects may use a candidateIds slot: include a setting requirement with
that ID in subjects and a verbatim sourceQuote containing its original-language label. Candidates
are proposals until Python validates them; never invent an object from a material adjective.
hold/reach actors are human; ownership release/transfer targets the manipulated prop, while
releaseTarget is the distinct receiving support/container prop, never the actor or held item.
Keep source-card order and action times; object registration is not proof of timing compliance.
Use stable ASCII subject IDs across every scene and revision. Keep the original user-language
name AND explicitly stated role in each subject label (for example, a supplied name plus student/teacher).
Never replace the source name with only a transliteration. Do not guess gender or age from a name.
Labels are source identity evidence for asset and dialogue linking, not decorative descriptions.
Human sizes are scale factors
relative to a 1.94m human (sizeMode=scale); use sizeMode=dimensions only for actual metre dimensions. Quadruped/bird sizes scale a 1m proxy; prop sizes are metres.
Positions are world metres, Z up, ground z=0; subject front is +Y, yaw is degrees around Z.
Each subject has initialState={{posture,facingTarget,facingPart}}. Use posture=standing/sitting/crouching/lying_down
for the requested initial pose, or null when unspecified. facingTarget is the stable ID of the
object the subject initially faces, or null. For mutual facing, set each subject's facingTarget
to the other subject. Do NOT calculate facing angles: with facingTarget use yaw=0 as a placeholder;
Python computes the initial heading from actual positions AFTER placement/support corrections.
An already-seated/lying subject starts in that pose at time 0; do not add a preparation beat.
When an initially seated subject uses a seat, include sit targeting that seat in the first beat;
Python applies its completed initial pose immediately, alongside any gesture or speech.
Sitting at a table or desk describes placement. Use each actual seat for support and keep the work
surface separate, unless the source explicitly seats the person on that surface.
Keep inherited action yaw=0 until an explicit later heading change; use turn for a later turn.
Initial facing sets the starting state, not continuous target tracking. Preserve explicit camera intent.
facingPart=head is an initial head-only look; body/null uses the existing whole-body initial direction.
An already seated person whose lower body stays fixed keeps the seat/body direction and uses head gaze.
For turn actions set bodyPart=head for head-only looks, body for whole-body turns; null keeps legacy body turns.
Set tracking=once to face the target's position at the action start and retain that direction;
continuous follows the target only during that action interval, then holds the ending direction.
During speak/idle/walk, explicit tracking=once/continuous with target consumes independent gaze:
bodyPart=head (or null) preserves the body; bodyPart=body explicitly tracks with the body.
Never infer gaze from an action target alone. Other actions use tracking=null when gaze is unspecified.
Head turns can accompany movement, gestures and speak;
they never change body/root position, seat contact or camera.focus. Keep neck turns within a natural range.
idle means retain the previous root position, height and heading; never use it as movement.
Props such as furniture are subjects of kind prop. Shapes are blocking geometry only.
User-specified distance/position/direction overrides inferred staging. Do not invent left_of/right_of
from mutual facing or separation. Use kind=distance with distance in metres and exact evidence for explicit separation.
Use initialOwnership=[{{prop,owner,hand,evidence}}] for props already held at time zero; [] otherwise.
hand is left/right as requested; evidence is the exact user quote. Holding a prop is NOT supported_by a human.
Never attach a person's root to a hand-held prop. initialOwnership owns that connection; do not also
emit attached_to/moves_with for the same owner/prop pair. Parent links are for actual carried/riding roots.
Keep possession during speech/movement/cuts. Use existing hold with ownership=release/transfer for an explicit
release/handover, otherwise ownership=null/keep. Action hand selects left/right, null preserves the default.
Actions have motion=null unless movement needs a reference: {{reference:absolute/target,distance,evidence,mode}}.
mode=approach stops near the target; mode=follow follows its moving endpoint while preserving spacing.
Use null when neither is specified. Never turn following a moving leader into approach to its old location.
absolute preserves an explicitly authored destination. target approaches the actual target after placement;
distance is requested travel in metres (one ordinary step .6m), or null for safe clearance. Do not cross the target.
Express approach then stop before the next sustained action. Python preserves a stop within the beat if needed.
Environment sizes use [width,depth,height]: floor/road/terrain/ceiling have broad XY and thin Z;
walls have broad XZ and thin Y. Keep explicitly unusual orientations in the object label.
An interior/room is open environment blocking, never one solid enclosing foreground cube.
Preserve intended surface extents, world placement and support relationships; do not hide required
surfaces to resolve occlusion. Python corrects unambiguous axis errors before resolving supports.
Each action's position/yaw are the END ROOT/FEET position/yaw, never a hand or held prop location.
Stationary reach/hold/point gestures keep the actor root on its established support; animate the prop separately.
Gesture and vocal channels never translate or rotate the actor root. Use an explicit movement/posture action for root changes.
Keep furniture footprints separate from standing actor roots and place cups on visible supporting surfaces.
Python interpolates root transforms from the prior state.
Every action lasts for its enclosing beat. Simultaneous posture or movement, arm gesture, and speech may share a beat. Use only one action per channel and do not combine posture change with movement in the same beat. Omitted actors hold their prior pose.
Use bow for a brief upper-body bow and natural return; crouch is a sustained lowered-knee posture,
not a polite bow. Include every explicitly named follower's locomotion, not just the leader's action.
Each action has role=speaker for dialogue, role=performer for physical action, role=observer for listening or
background reactions. Prefer OMITTING idle observers entirely. Observers do not become camera
targets in scope=performers. Dialogue MUST use role=speaker and action=speak (small speaking gestures), not idle;
keep the actual words in intent. This silent proxy does not animate phoneme lip-sync.
purpose=performance is a requested action; purpose=introduction is an establishing beat;
purpose=wait is an explicitly requested pause. Untimed idle introductions are removed by Python.
Use only supported actions. Split successive actions into separate beats. target is an entity ID for directed gestures; point may target the reserved camera reference, otherwise null.
For both-hand waving use wave_both; for a hand-heart use hand_heart; for clapping use clap;
for a kick use kick, for a foot stomp use stomp, and for broad dance blocking use dance.
Use kick_left or stomp_left when the left leg is specified. Use salute, handshake, push,
pull and arms_up for those gestures; step_side, step_back and foot_tap use the left foot.
Use existing kick and stomp for the right foot. Represent unlisted detailed gestures with
the closest supported limb motion while retaining the original description.
These are approximate limb movements; preserve detailed hand/foot intent in descriptions.
Do not invent a replacement for an unsupported defining
action: use the nearest blocking motion while preserving the full original action in description,
which is forwarded to the final video model. Do not promise detailed fingers, expressions or sound
in the 3D proxy. Preserve that intent in descriptions. The previs MP4 itself is silent.
Beats cover the complete requested performance in order. card is a zero-based scenario-card index;
cover all supplied cards in order, with MULTIPLE beats per card when needed. Without cards use card=0.
For sequential greetings/individual close-ups, write one beat per speaker in the requested order.
For simultaneous group actions, put every participating member's action in the SAME beat.
weight is relative screen time (positive); seconds=null lets Python allocate the remaining duration
by weight. Set seconds to a number ONLY for timing explicitly requested by the user.
For seconds, copy the exact original duration phrase into timingEvidence.
appearanceDefaults contains sparse subject/attributes records (name/value strings) for explicitly specified
global appearance. Use character appearanceDefaults only in the opening beat; subsequent beats inherit.
Use appearanceChanges only for explicit user changes; otherwise use [].
Use stable object IDs, consistent attribute names, and only stated facts; assets define unspecified appearance.
Use separate clothing and hair attributes for explicitly requested wardrobe and hairstyles, including descriptions in prose.
For those defaults copy the user's exact attribute wording without translating or embellishing it. Omit unspecified styling.
An appearanceChanges record additionally needs sourceQuote copied from the explicit change request.
Python establishes opening appearance once, then applies persistent explicit changes; changes override defaults
until explicitly changed again. Camera cuts, emotion and actions never authorize appearance changes.
Describe appearance only, never identity IDs, voice, posture or movement in these attributes.
An explicitly requested untimed wait also needs its verbatim wait phrase in timingEvidence; otherwise use null.
requirements lists concise explicit constraints with id, kind, sourceQuote copied verbatim from request,
and zero-based beats implementing it, value (framing/transition/action enum or null), subjects (stable IDs).
For individual close-ups list a separate camera requirement value=close per speaker. For a cut request
use value=cut. Setting/appearance/dialogue requirements use value=null and remain semantically unverified.
Include all named performers, sequential acts, required props,
framing and transition instructions. Use [] only when there are no explicit requirements.
Never combine successive camera framings or actor actions into one beat, even within one card. Do not write
start/end times; Python assigns contiguous intervals starting at 0 within the requested duration.
camera.focus is the ordered list of stable subject IDs to FILM, independent of action subjects/targets.
For an individual close-up include ONLY that individual, even during dialogue or interaction.
For a reaction shot film the reacting subject; the off-camera speaker/action continues unchanged.
For a group shot list all intended filmed subjects. Keep the same ordered focus list and camera setup
across speaker/action changes when a fixed group camera is requested. Do not add interaction partners,
observers or context props to an explicit focus list unless they belong in the requested shot.
Use focus=null only when filming subjects are unspecified. Only then Python falls back to scope:
performers derives actors/partners; all includes the whole cast. Never change action.target to select
a camera subject. An introductory shot may have its own focus while the first action already happens.
intent preserves dialogue and detailed performance intent;
do not put unimplemented camera changes or additional actions only in prose: encode them as beats.
Camera smoothing preserves movement continuity only; keep required filmed subjects visible and
keep off-camera actions executing rather than removing them or widening the shot.
Python executes the selected camera subjects. close crops to upper/head geometry, medium to upper body,
full frames whole subjects, wide leaves more space. Python measures actual animated geometry.
locked fixes camera for the interval, track follows subjects, orbit interpolates azimuth toward
end_azimuth, pan keeps camera position fixed and rotates to follow moving focus subjects,
push moves closer without cropping. Azimuth 0 looks from +Y at the subject's front;
90 looks from +X. With default yaw 0 and no explicit user camera direction, set
azimuth=end_azimuth=0 in every scene and do not use orbit. For rotated subjects,
align the camera with their actual front (azimuth=-yaw), not a fixed world side.
Only explicit user view-angle overrides receive camera.directionEvidence: copy the exact source phrase.
Use null otherwise; Python enforces frontal default and removes unrequested orbit.
Keep this frontal direction through tracking, close-ups and pull-backs.
Elevation is a finite number in degrees above the target, from
{CAMERA_ELEVATION['minimum']} to {CAMERA_ELEVATION['maximum']} inclusive. Use the same camera intent between scene
intervals for continuous shots. camera.transition controls entry into each shot: cut switches
immediately, continuous moves smoothly. Honor explicit cut/fixed-shot-switch requests with cut;
use continuous for explicit continuous movement or when unspecified. locked concerns only
movement WITHIN a shot; it does not prohibit a cut at the start of the shot. Keep all required
interaction partners executing even when off-camera; never enlarge explicit camera.focus to include them.
Do not change duration/aspect; those are server-owned inputs.
"""

# One complete response demonstrates the exact schema used by the design call.
PLAN_EXAMPLES = ({
    'request':'한 사람이 제자리에서 오른손을 흔든다. 카메라는 정면 미디엄 고정 샷.',
    'response':{
        'flow':{'initialContext':'One person is standing.','finalContext':'The same person remains in place after waving.'},
        'description':'One person waves in place.',
        'subjects':[{'id':'actor_a','label':'person','kind':'human','shape':'cylinder',
            'color':[.5,.5,.5],'size':[1,1,1],'position':[0,0,0],'yaw':0,'sizeMode':'scale',
            'initialState':{'posture':'standing','facingTarget':None,'facingPart':None}}],
        'background':[.2,.2,.2], 'appearanceDefaults':[],
        'beats':[{'card':0,'purpose':'performance','intent':'Wave the right hand without moving.',
            'weight':1,'seconds':None,'timingEvidence':None,
            'appearanceDefaults':[], 'appearanceChanges':[],
            'continuity':{'mode':'continue','sourceQuote':None,'outcome':'Wave in place without changing location.','endStates':[]},
            'actions':[{'subject':'actor_a','action':'wave','position':[0,0,0],'yaw':0,
                'target':None,'bodyPart':None,'tracking':None,'motion':None,
                'hand':'right','ownership':None,'faceCamera':False,'role':'performer'}],
            'camera':{'focus':['actor_a'],'framing':'medium','movement':'locked',
                'azimuth':0,'end_azimuth':0,'elevation':0,'transition':'continuous',
                'scope':'performers','directionEvidence':None}}],
        'relations':[], 'initialOwnership':[],
        'requirements':[
            {'id':'req_action','kind':'action','sourceQuote':'오른손을 흔든다.',
             'beats':[0],'value':'wave','subjects':['actor_a']},
            {'id':'req_camera','kind':'camera','sourceQuote':'정면 미디엄 고정 샷.',
             'beats':[0],'value':'medium','subjects':['actor_a']}],
    },
},)

PLAN_INSTRUCTIONS += (
    '\nCOMPLETE RESPONSE EXAMPLE: request/response pair illustrating the full output schema. '
    'Return only your scene response, without this wrapper. Use the actual request and schema; '
    'do not copy example people, IDs, actions, camera or timing into unrelated scenes.\n'
    + json.dumps(PLAN_EXAMPLES[0], ensure_ascii=False, separators=(',', ':'))
)
