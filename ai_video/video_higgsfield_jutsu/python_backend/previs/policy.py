"""Previs authored-direction schema policy and fixed design budget."""
from ..scene_contract import CAMERA_ELEVATION


DESIGN_ATTEMPT_LIMIT = 1

PLAN_INSTRUCTIONS = f"""You direct a 3D blocking previs. Return only concise direction JSON, no analysis.
Write one ordered beats sequence, not independent action tracks and camera scenes.
Each beat owns its actions and camera together. Python derives both from that same beat.
Use the minimum necessary subjects and beats.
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
Supported kinds: left_of/right_of and behind/in_front_of. Set referenceFrame=screen by default:
left/right refer to the viewer of the first reference shot; front/behind refer to camera depth.
Use referenceFrame=world only for explicit world axes, or object for explicit target-object orientation.
Use scope=entire only when a relation must persist throughout,
otherwise initial. evidence is the short user phrase supporting that relationship.
Do not infer a screen-relative direction as a world direction when the camera changes.
Preserve the initial camera reference as cameras change; do not reposition objects solely to preserve screen order in later shots.
Use kind=unsupported for required relations that cannot be represented faithfully; never silently omit them.
Use stable ASCII subject IDs across every scene and revision. Human sizes are scale factors
relative to a 1.94m human; quadruped/bird sizes scale a 1m proxy; prop sizes are metres.
Positions are world metres, Z up, ground z=0; subject front is +Y, yaw is degrees around Z.
Props such as furniture are subjects of kind prop. Shapes are blocking geometry only.
Each action's position/yaw are the END ROOT/FEET position/yaw, never a hand or held prop location.
Stationary reach/hold/point gestures keep the actor root on its established support; animate the prop separately.
Gesture and vocal channels never translate or rotate the actor root. Use an explicit movement/posture action for root changes.
Keep furniture footprints separate from standing actor roots and place cups on visible supporting surfaces.
Python interpolates root transforms from the prior state.
Every action lasts for its enclosing beat. Simultaneous posture or movement, arm gesture, and speech may share a beat. Use only one action per channel and do not combine posture change with movement in the same beat. Omitted actors hold their prior pose.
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
An explicitly requested untimed wait also needs its verbatim wait phrase in timingEvidence; otherwise use null.
requirements lists concise explicit constraints with id, kind, sourceQuote copied verbatim from request,
and zero-based beats implementing it, value (framing/transition/action enum or null), subjects (stable IDs).
For individual close-ups list a separate camera requirement value=close per speaker. For a cut request
use value=cut. Setting/appearance/dialogue requirements use value=null and remain semantically unverified.
Include all named performers, sequential acts, required props,
framing and transition instructions. Use [] only when there are no explicit requirements.
Never combine successive camera framings or actor actions into one beat, even within one card. Do not write
start/end times; Python assigns contiguous intervals starting at 0 within the requested duration.
camera.scope=performers follows the actors/objects in that beat's actions and their target partners;
scope=all includes the whole cast. There is no independent focus list. An introductory group shot
uses scope=all while the first requested action is already happening. A group finale includes
all participating actions and scope=all. intent preserves dialogue and detailed performance intent;
do not put unimplemented camera changes or additional actions only in prose: encode them as beats.
Camera smoothing preserves movement continuity only; it must not hide required actors or actions.
Camera subjects are derived by Python from each beat. close crops to upper/head geometry, medium to upper body,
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
interaction partners in focus. Do not change duration/aspect; those are server-owned inputs.
"""
