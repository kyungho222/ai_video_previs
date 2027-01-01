"""Previs authored-direction schema policy and fixed design budget."""
from ai_video.model_gateway.routing import FALLBACK_MODEL

DESIGN_ATTEMPT_LIMIT = 1
DESIGN_REGENERATION_LIMIT = 0
OBJECT_LINK_REGENERATION_LIMIT = 1
RUNTIME_CORRECTION_LIMIT = 0
PARTIAL_AI_CORRECTION_ENABLED = False
PREFLIGHT_AI_CORRECTION_ENABLED = True
DEFAULT_INITIAL_DESIGN_MODEL = 'gemma4-26b-a4b-it'
INITIAL_DESIGN_STAGE = '프리비즈 장면 설계'
DEFAULT_REPAIR_MODEL = FALLBACK_MODEL
PARTIAL_REPAIR_STAGE = '장면 어댑터 필수값 보완'
PREFLIGHT_REPAIR_STAGE = '프리비즈 실행 전 검증 보정'
DESIGN_REPAIR_STAGE = '프리비즈 장면 설계 보정'
REPAIR_INSTRUCTIONS = '''Correct only the errors listed in executionFeedback. Use the original request and
source cards as evidence and the object registry for valid IDs. Return a complete direction object
in the supplied schema. Keep unaffected objects, relationships, beats, actions, dialogue, camera,
timing and source evidence intact. Preserve explicit concurrency, including shared vocal windows.
Do not delete requirements or invent evidence to pass validation. Return JSON only.'''

INITIAL_SEQUENCE_INSTRUCTIONS = """Plan the full sequence before filling the JSON. Work across cards as
opening state -> ordered change -> resulting state -> next opening. Keep source actors, targets and
camera subjects separate. For each object operation, decide whether the item starts held, is acquired
on screen, changes owner, is released or simply stays held. Represent the prerequisite and resulting
state with executable beats and carry the same IDs across cuts. Use initialDesignEvidence and
sourceEventStates as source-backed aids, including their explicit camera constraints.
When an event specifies a target ID, include it on the executable action. For prop_use, use a
supported proxy action directed at that prop. When the actor holds the item during use, put
the actual acquisition before use unless the source establishes opening possession. Do not
put acquisition only in outcome or heldAfter. Picking up an unowned prop uses hold with
ownership=keep. Use transfer only when another registered actor already owns that same item.
For small controls, block the named prop, the holding hand, body pose and the timing of the
result or cut. Defer finger articulation and fine operations to the final video. Use press_button
only when the user explicitly asks for a close-up of the operation itself. In other shots a built-in
control is part of its host prop. Do not create a separate button or acquire a control.
Use a separate timed beat when a screen visibly changes. For each such event, link the display ID
to that beat using a source-backed action or screen_text requirement. Keep the actor and holding hand
visible in the action shot when requested. Preserve pickups, posture, and opening possession.
If evidence is absent, read the original request; the aids are not exhaustive.
Use one beat per necessary change in action/state or camera view. Combine compatible simultaneous actions;
avoid extra beats for properties that carry forward. Return only the existing direction JSON schema."""

PLAN_INSTRUCTIONS = f"""You direct a 3D blocking previs. Return only concise direction JSON, no analysis.
Write an ordered sequence of beats, with action and camera authored together.
First define flow.initialContext and flow.finalContext for the whole request, then develop each beat as
an extension of the preceding situation. Each beat's continuity gives mode=continue by default,
its intended outcome, and sparse endStates only for explicit spatial goals. Each goal has subject,
sourceQuote copied verbatim, and EITHER world position OR target plus world-axis offset (metres);
use null for unused fields. Python resolves target endpoints and carries prior state into the next beat.
Use [] when no explicit endpoint goal exists; do not guess a goal merely because another shot begins.
Plan intermediate arrival before any later shared travel.
Camera cuts change the view, never the situation. time_jump/location_change require a verbatim
sourceQuote; otherwise use continue and null. An explicit move or return to another setting starts
a location_change beat even during one continuous performance. Begin descriptions of established
settings with "Setting: <place and stated time of day>." Keep the same actor IDs across locations.
Resolve all cards' actors, manipulated items, supports and gaze targets before assigning beats.
A container and the item taken from it have distinct IDs. Use the item as the grasp target and
carry its holder into subsequent cards until an explicit release or transfer. In continuity.heldAfter
record the intended owner and prop with a verbatim sourceQuote when the source establishes possession;
use [] otherwise. Do not repeat the pickup at the next cut. Use the named gaze
target even when it lies outside the shot. Link each required state change to executable actions;
an intent or outcome sentence alone does not execute it. Unchanged posture, props, relationships and appearance
persist. Do not reinterpret an ongoing pursuit or interaction as a fresh independent scene.
Emit every required objectRegistry ID exactly once, including separate instances of the same prop. Keep each instance's ID through support, pickup and release.
When the response schema contains beatsByCard, put one or more beats in each sourceCards.outputGroup.
Python supplies the card ID for those beats. For requirements.beats, use zero-based indices across
the full sequence, counting each beat in sourceCards order. With a flat beats schema, copy the corresponding
sourceCards.card into beat.card when available and include every source card in order.
Use sourceCards.wardrobeAssignments as per-wearer clothing evidence. Resolve each wearer to its own
registry ID. Preserve the original scene prose and dialogue, and prioritize explicit user revisions.
Use sourceEventStates as a checklist for explicit actions in each card. For each essential
action, emit its executable action and actor under the correct card and link the exact source quote
with requirements.beats. Include prerequisites, the directed reaction and the resulting state in order.
For explicitly requested physical outcomes, also add requirements with kind=measurement,
a verbatim sourceQuote and the implementing beats. Use these machine-readable values and
ordered subjects: gaze [actor,target]; initial_hold [holder,item] for an item already held at the start;
acquire [holder,item] for a grip acquired on screen; retain [holder,item]; open [actor,item]; close [actor,item];
hold_to_chest [holder,item]; reach [actor,item] for extending a hand toward an object; touch [actor,item]
for contact without taking possession. Use reach for both non-owning gestures in the action track.
For continued handling across a cut, retain must cover the pickup
beat and the following handling beats. Emit separate checks for different outcomes even when
they share a quote. Use registered IDs. A check describes the goal independently of whether the
action was authored correctly. For a readable with a cover, use read_book to open it and close_book to close it.
Split successive actions that occupy the same channel into distinct beats. A change of view, speech,
or a generic reach is insufficient for an authored entrance, exit, or object manipulation.
Allocate brief transitions and gestures enough time to register, and preserve the total card window.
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
Plan support before positions, motion, and camera. Use registered physical support IDs in an initial
supported_by relation for every explicitly authored grounded posture (standing, seated, floor-seated,
crouched, kneeling, lying or prone). For a later posture change, put the support ID in that action's
target. Lean uses the contact object as its target. Keep the ground or platform through its authored
interval and release the previous support on a real transition. Never bind a work table as the seat.
When sitting at a table entails a seat but none is named, use a reserved candidate chair, bind it
with supported_by to the actor and cite the exact sitting-at-the-table phrase as evidence.
Frame the actor and work surface together when the opening establishes that relationship, while
honoring explicitly restricted framing. Ordinary ground can be a single source-backed floor candidate.
Plan initial spatial relations before numeric positions, actions or camera. Use registered IDs.
For every person already sitting around a table, emit a separate seated_around relation to that table.
For people sharing a sofa or bench, emit seated_along for each occupant. These are object-local
initial relations; cite the opening phrase and use position=null to delegate the seat coordinates.
Give explicitly requested coordinates and preserve separately assigned chair supports, facing and
adjacency constraints. The table anchors the layout; use supported_by for the actual seat or prop
support. For an authored group shot, include all the intended people in camera.focus; retain
intentional singles and close-ups. Return relations separately from subject geometry.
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
Use scope=entire only when a relation holds through every beat. For an initial placement use initial;
later seat, terrain or prop interactions belong to their action beats. Evidence is the exact supporting phrase.
Keep an object's spatial role in relations or an explicit target-relative endpoint. Use its registered ID in
camera.focus when the shot includes it. An action target describes what that action affects or looks at.
Being positioned in front of an object does not imply reaching for or touching it.
Do not infer a screen-relative direction as a world direction when the camera changes.
Preserve the initial camera reference as cameras change; do not reposition objects solely to preserve screen order in later shots.
Use kind=unsupported for required relations that cannot be represented faithfully; never silently omit them.
Use objectRegistry as the fixed identity table: preserve its IDs and kinds, return every required
object, and design its geometry/actions without replacing its identity. All references use those IDs.
The scene permits at most 15 human subjects, including registered people and candidates.
Only missing essential objects may use a candidateIds slot: include a setting requirement with
that ID in subjects and a verbatim sourceQuote containing its original-language label.
Read the complete authored cast before allocating action and camera roles. If an explicit group
count requires additional people, keep any registered members and give each missing member a
separate candidate ID. Use one setting requirement with value="cast_group", subjects containing
all members of that group, and the exact source phrase stating the people and their total count.
Treat the count as the group size, including people already registered. Never duplicate an existing
person or add an unnamed person without source evidence. Candidates remain proposals until Python validates them.
Never invent an object from a material adjective.
hold/reach actors are human; ownership release/transfer targets the manipulated prop, while
releaseTarget is the distinct receiving support/container prop, never the actor or held item.
Use stable ASCII subject IDs across every scene and revision. Keep the original user-language
name AND explicitly stated role in each subject label (for example, a supplied name plus student/teacher).
Never replace the source name with only a transliteration. Do not guess gender or age from a name.
Labels are source identity evidence for asset and dialogue linking, not decorative descriptions.
Human sizes are scale factors
relative to a 1.94m human (sizeMode=scale); use sizeMode=dimensions only for actual metre dimensions. Quadruped/bird sizes scale a 1m proxy; prop sizes are metres.
For animals, put the species in each subject label (e.g. Cat, 말, 오리), keep a separate ID per animal, and use quadruped or bird. Use walk/run for ground travel and fly for airborne birds; keep their movement, timing and targets in the existing action fields.
For terrain and water, use local proxy dimensions around the action and preserve the shore, ground and water placement. Keep each size axis at or below 20 except the horizontal metre dimensions of sand, which may reach 50 when needed to support the action.
Positions are world metres, Z up, ground z=0; subject front is +Y, yaw is degrees around Z.
Each subject has initialState={{posture,facingTarget,facingPart}}. Use the schema posture matching the requested initial pose, including prone,
kneeling and floor_sitting, or null when unspecified. facingTarget is the stable ID of the
object the subject initially faces, or null. For mutual facing, set each subject's facingTarget
to the other subject. Leave yaw null unless the source specifies an explicit numeric heading.
Python computes the initial heading from actual positions after placement and support corrections.
An already-seated/lying subject starts in that pose at time 0; do not add a preparation beat.
For an already seated subject on furniture, use first-beat sit.target to bind the seat at time 0;
it initializes support without animating a new sit or delaying concurrent gesture or speech.
Sitting at a table or desk describes placement. Use each actual seat for support and keep the work
surface separate, unless the source explicitly seats the person on that surface.
Leave inherited action yaw null; use turn with its registered target for a later heading change.
Initial facing sets the starting state, not continuous target tracking. Preserve explicit camera intent.
facingPart=head is an initial head-only look; body/null uses the existing whole-body initial direction.
An already seated person whose lower body stays fixed keeps the seat/body direction and uses head gaze.
For turn actions set bodyPart=head for head-only looks, body for whole-body turns; null keeps legacy body turns.
Set tracking=once to face the target's position at the action start and retain that direction;
continuous follows the target only during that action interval, then holds the ending direction.
During speak/idle/walk, explicit tracking=once/continuous with target consumes independent gaze:
bodyPart=head (or null) preserves the body; bodyPart=body explicitly tracks with the body.
Never infer gaze from an action target alone. Other actions use tracking=null when gaze is unspecified.
For paired contact use handshake, hold_hands, hug, high_five, fist_bump, shoulder_link,
shared_heart, link_arms, pat_shoulder, pat_head or assist with the other human as target. Approach within arm reach
before contact; keep separate torso positions. High five and fist bump use a single brief
contact. For side-by-side shoulder link, shared heart or hand-holding, use the inside hands,
matched heading and spacing, and aligned movement windows when walking together.
For selfies, use selfie on the phone holder, keep that phone's ownership, and treat its built-in
shutter as part of the phone. For a held device distinguish raising it for framing (selfie),
operating its screen (use_phone), turning the held screen toward the viewers (show_phone, target=phone,
interactionTarget=the other viewer when specified), and enlarging a photo by double tap (zoom_phone).
Give each requested operation its own time window. A reach toward an already held phone does not raise it,
and hold or nod alone cannot implement showing or zooming.
Use separate timed actions and head targets as the source switches attention. Keep the seated
pelvis and root fixed during hand and head actions. Include visible support and setting geometry
when the request establishes a seat or location; a background color alone cannot convey furniture. Register a separate shutter control only when explicitly requested. Use independent
head gaze toward the phone for both people. For a simple toast, use one raise_hand action per actor
with the cup-holding hand. Keep established cup ownership and the actor's root. Use reciprocal
toast actions only when the source explicitly requires cups to touch. Each actor targets their own
held cup and uses the partner's cup as interactionTarget in the same interval. Do not add a generic
gesture on top of the arm motion.
For back-to-back blocking face opposite directions with backs close and roots separated.
For collective walks, greetings, arrivals and seating, bind every participating actor and give each a
compatible action in the same window. A look or conversation can run during a walk and must not replace it.
Use a shared route reference and relative formation, preserve leaders and followers, and let execution compute
each endpoint and seat. Keep every requested member in a group shot. Use an environment-only camera only
when explicitly requested. For paired dance, waves, claps and synchronized jumps, align action windows and keep independent
rigs, silhouettes and grounded transitions. Use hand_heart independently when each person poses.
For contact, author the selected actor, partner or prop IDs, hands, and action windows in their
actual space. Keep forbidden actions out of the scene and respect explicit times and ordering.
Use aligned reciprocal actions for synchronized two-sided contact. For ball play, keep the same ball ID
through strike, release, travel and reception. Use prop move endpoints for contact-driven trajectory phases;
motion.mode ballistic represents a thrown or kicked object, bounce a ground rebound, and roll grounded travel.
Use drop for passive falling or an item slipping from a grip. Start at release, then descend to the
source-backed destination. Do not infer upward launch or a throw from falling alone. Separate changes
of direction or ownership into their own phases. For a tool strike, target names the actor's own held
tool and interactionTarget names the struck object. Register separate tools and ownership for each actor.
Use explicit blocking geometry for requested play areas and boundaries, and distinct actor destinations.
Author each ball phase near the corresponding release and reception instead of stretching one flight
across a long beat. Add camera phases when the requested coverage switches between action subjects.
Specify the initiating hand if requested. For hand holding or support while walking, retain both locomotion
tracks. Use target-relative alongside with an initial lateral gap for walking together, and follow for
trailing someone. Use bow for a bowed greeting, listen with a human speaker as the target for a listening reaction,
and gesture with the recipient as target. Set facing/seat relations for face-to-face or side-by-side seating.
For head-only motion use look_forward, head_down, head_up, nod, shake_head, head_tilt, avert_gaze
or look_around. Use turn with bodyPart=head for a left/right turn, an identified person or object,
or the camera (target=camera). Use continuous for tracking the moving target and once for holding
the direction acquired at the start. Head-only turns never rotate the torso or camera.
Use headAngle only when specifying a neck angle/amplitude (signed for tilt and gaze aversion).
A target on avert_gaze identifies where to look away from. Nod, shake and scan return to the prior gaze.
Place successive head motions into separate intervals; head motion may overlap speech or movement.
Keep neck turns within a natural range and preserve seat contact and camera.focus.
idle means retain the previous root position, height and heading; never use it as movement.
Props such as furniture are subjects of kind prop. Shapes are blocking geometry only.
For authored road driving, register the vehicle root and visible road geometry. Emit vehicle move tracks
with world-space endpoints along the same travel lane and heading along the lane at each endpoint.
For curves use consecutive timed movement beats following the bend, preserving continuous position
and heading without cutting across the curve. Keep the road fixed in world space.
Use inside/rides_with for occupants and attached_to for cabin fixtures so they move with the vehicle.
A camera widening from the cabin must preserve the vehicle-to-road placement. Preserve expressly
requested lane changes, stops and departures from the road.
User-specified distance/position/direction overrides inferred staging. Do not invent left_of/right_of
from mutual facing or separation. Use kind=distance with distance in metres and exact evidence for explicit separation.
Use initialOwnership=[{{prop,owner,hand,evidence}}] for props already held at time zero; [] otherwise.
A later use is never evidence of opening possession. A prop first resting on a surface has initial support, then a pickup before use; do not make its surface support last the entire scene.
hand is left/right as requested; evidence is the exact user quote. Holding a prop is NOT supported_by a human.
Never attach a person's root to a hand-held prop. initialOwnership owns that connection; do not also
emit attached_to/moves_with for the same owner/prop pair. Parent links are for actual carried/riding roots.
Keep possession during speech/movement/cuts. An action on a held prop changes only what the request specifies.
For a handheld performance prop, preserve the hand and time the hold with the corresponding vocal action.
Keep an explicit raise-to-use instruction in the action requirements. If the prop starts elsewhere,
use reach before hold, then the requested vocal interval.
Closing or adjusting a held item does not put it down. Use hold with ownership=release/transfer only for an explicit
release/handover; otherwise keep possession. Preserve unsupported operations as action requirements with exact quotes.
Action hand selects left/right; null preserves the default.
Actions have motion=null unless movement needs a reference: {{reference:absolute/target,distance,evidence,mode}}.
Use walk for travel on foot and run for running/sprinting with natural acceleration and a stop.
Use jump only for a leap with takeoff and landing. Use motion.mode=slow for steady low-speed walking,
backward or sideways to retain body heading, and a later movement beat with endpoint yaw for a route turn.
Use approach/retreat for moving nearer to/away from the target, and follow for maintaining distance
throughout. For follow, motion.distance is the requested gap; for approach/retreat it is travel distance.
Use detour with the obstacle as target (an absolute destination); use stairs_up/stairs_down/ramp with
the registered terrain prop as target and an endpoint on or beyond it. Use a separate idle beat for a
specified hold after arrival. Preserve explicit destinations and timing.
Use null when neither is specified. Never turn following a moving leader into approach to its old location.
For actor travel, use absolute only for a source-specified world destination; copy its evidence.
Use target when approaching an object. Set the action target to that registered object ID;
Python resolves its actual position and clearance. Use distance only for a source-specified amount (one ordinary step .6m);
otherwise null. For a person explicitly passing another person, use walk/run with motion.mode=pass_by,
reference=target, the registered person as target, and a verbatim source quote. Leave distance, position
and yaw null: Python computes the route around and beyond the other person. For an approach, stop before
the target. For qualitative travel along a surface, retain its identity and direction without inventing a distance.
For ordinary walking or running with no named destination, choose a reachable blocking endpoint
along the indicated route, distinct from the actor's starting position. Treat it as staging,
with no claimed source-specified distance. Never issue motion.reference=target with a null target.
Use successive beats in the same card for explicitly ordered major actions, including a required stop before
a subsequent gesture. Keep simultaneous reactions on their own actor and carry sustained posture/gaze
across those beats. Use the same camera until a cut is requested. Express approach then stop before the next sustained action. Python preserves a stop within the beat if needed.
Use propPlacementDefaults for registered props with no requested dimensions. Preserve explicit dimensions and their source
in a setting requirement. Leave hand/contact offsets, facing angles and reach distances to the existing runtime.
Environment sizes use [width,depth,height]: floor/road/terrain/ceiling have broad XY and thin Z;
walls have broad XZ and thin Y. Keep explicitly unusual orientations in the object label.
An interior/room is open environment blocking, never one solid enclosing foreground cube.
Preserve intended surface extents, world placement and support relationships; do not hide required
surfaces to resolve occlusion. Python corrects unambiguous axis errors before resolving supports.
Action position/yaw describe the end root/feet transform. Leave them null for stationary or
target-relative actions so Python inherits or computes them. Retain explicit source coordinates and headings.
Stationary reach/hold/point gestures keep the actor root on its established support; animate the prop separately.
Only an explicit movement/posture action can change the actor root.
Keep furniture footprints separate from standing actor roots and place cups on visible supporting surfaces.
Python interpolates root transforms from the prior state.
Keep fine-grained performance details, facial expressions and emotions as reference direction for
the authored scene. Keep scene and action timing anchored to the principal actions. A compatible
expression overlay may share an existing beat with speech, gaze or body action.
Use speak only for the assigned performer and their requested interval, including when offscreen.
When the source places an action before or after dialogue, give it its own beat outside the speak
interval. Use separate beats for explicit succession even when the actions use different channels.
When the source directs a performer to look at an object, author an actual head gaze targeted at
that object. A camera focus or an arm action does not establish gaze.
Distinguish simultaneous speech from an interruption after a speaker begins.
Listening requires an actual human speaker. For a silent pause or breath before speaking, preserve the pause
and use only the requested gaze. In the source beat, direct eye contact with the lens uses
action=turn, bodyPart=head, target=camera, tracking=continuous unless the user specifies a fixed glance.
This is an independent gaze channel, compatible with concurrent speech, gestures and body motion.
Never put the virtual camera in relations or subjects, set a distance to express gaze,
or use initialState.facingTarget for lens gaze. Camera.focus tells the camera whom to film,
not where the actor looks. Keep separate authored body turns and camera settings.
Facial reactions do not create speech or audio. Specify separately only when the source requests it.
Actions last for their enclosing beat. Compose concurrent root, arm, speech and gaze channels;
include a locomotion action when talking or gesturing while moving. Only root actions move the root.
Use one action per actor per channel in each beat. Reach and gesture share the arm channel;
look_forward, listen and head turns share the gaze channel. Represent one motion once. Put distinct
successive motions on the same channel in separate beats on the same card and continue the camera when
no cut is requested. Keep supported independent hand actions, such as holding different props in
explicit opposite hands with ownership null/keep. Different channels can run simultaneously.
Keep posture changes and locomotion in separate beats. Omitted actors retain their prior pose.
Put camera movement in beat.camera. For a shot with only camera movement and no actor action, actions may be empty.
Use bow for an upper-body bow and return. For an explicitly kneeling bow, establish the kneeling posture
before or during the approach to the bow and keep the named floor as its support. A crouch is a sustained lowered-knee posture,
not a polite bow. Use kneel for knees on a support, lie_down face up and lie_prone face down;
name a bed or sofa as the action target, or use null for the floor. Use sit with a seat target for
furniture and null for floor sitting (initialState.posture=floor_sitting if initially on the floor).
When someone sinks into a seated position (바닥에 주저앉다), use sit with target=null.
Reserve fall for actual loss of balance or a fall ending down. Preserve the preceding event order.
Use lean with a registered wall, column or furniture behind the actor and feet within reach. Use
bend for sustained forward bending (may share a beat with reach), bow for a greeting and return.
Use stand_up to return upright. For rising and then walking, use separate beats; a seat used only before
rising is an initial support. Include each explicitly named follower's locomotion.
Each action has role=speaker for dialogue, role=performer for physical action, role=observer for listening or
background reactions. Prefer OMITTING idle observers entirely. Observers do not become camera
targets in scope=performers. Dialogue MUST use role=speaker and action=speak, not idle;
keep the actual words in intent. This silent proxy does not animate phoneme lip-sync.
purpose=performance is a requested action; purpose=introduction is an establishing beat;
purpose=wait is an explicitly requested pause. Untimed idle introductions are removed by Python.
Use the schema's action enum. target is an entity ID for directed gestures; point may target camera.
Use raise_hand (one hand) or arms_up (both), then lower_arms to lower from that pose. Use reach to
extend to a registered target or explicit world handPosition. handPosition is only for explicit reach/point
coordinates and never replaces root position. Use hand=left/right when specified, wave/wave_both for
waving, clap for repeated palm contact, cross_arms or clasp_hands for sustained arm poses.
Use hands_in_pockets, touch_head, rest_chin, cover_face or hands_on_hips for self-contact.
Keep explicit hand roles for blocking and physical contact. Use a simple arm gesture with dialogue
when the source requests it and the actor is free to gesture. Keep hand hearts and finger
choreography in intent for final-video direction. Reserve reach for a distinct registered target or an
explicitly supplied hand position.
For pickup use reach then hold with the same prop and hand.
Use stand_up before walking away from a seat. Name the container separately from the item,
place the item on its reachable surface from the first frame, then walk to the container, reach
and hold at arrival. Carry the item into later shots. Use cradle with the already held item ID
for bringing it against the chest. Opening and cradling are successive beats when both are requested. To place it, use hold with
ownership=release and releaseTarget=the destination surface.
For handing/receiving use a receiver hold with ownership=transfer, the registered prop and receiving
hand; establish the donor's ownership first. For moving a prop by push/pull, target the prop and use
motion.distance for a requested distance. Establish contact before it moves.
Use open_door/close_door and open_drawer/close_drawer for visible state changes.
For a small control use press_button only for an explicitly requested close-up of operating it;
otherwise preserve the hold, posture, and any visible result or cut at the requested time.
Use use_phone, answer_phone, read_book, turn_page, write, type_keyboard, use_mouse, drink, eat, pour
or wear_bag with the registered prop as target. The writing surface or pour recipient goes in
interactionTarget. Establish the required held tool, cup, phone or bag first. Allow clearance and physical reach.
For type_keyboard set target to the keyboard and interactionTarget to null. Set unused interactionTarget fields to null.
Environment combinations (use registered objects and preserve authored intervals):
- Bed/bath: start lying on the bed; sit_up targets it and stand_up follows. Use remove_blanket and
  two-arm stretch; wash_face, wash_hands targeting the sink, or brush_teeth/wipe_face with the held tool.
- Kitchen/seats: chop uses held knife and ingredient; use_cooking_tool uses held utensil plus
  interactionTarget vessel/surface. Pull the chair before sitting; for swivel use matching chair/actor
  yaw while seated or chair turn with moves_with.
- Car: same vehicle for seat and controls. Use fasten_belt/unfasten_belt, steer (both hands, signed
  gesture yaw), press_pedal (hand selects foot), and shift_gear. Approach, enter, sit.target=car and
  rides_with while occupied. Stop, stand_up.target=car, then walk outside. Steering does not move the car.
- Transit/trails: balance/grab_overhead on strap. Sliding panels keep the door root fixed; open_slide,
  cross, and close_slide only if requested. wear_bag attaches the held bag; remove_bag returns it to
  the specified hand, with any requested walking between. Hold the pole for pole_plant; step up onto
  the rock's actual upper support surface.
- Ball: kick/kick_left or throw_arm with a ball route beginning at contact/release; reach+hold at arrival.
  Dribbling pairs locomotion with short contacts along the ball route and no permanent foot attachment.
- Gym: curl_weight/bench_press use held weights; start bench press lying. Squats separate crouch and
  stand_up. Treadmill is both in-place walk/run target and support. Rack weights via ordinary hold/release.
- Events: hold microphone while speaking; receiver holds to transfer award. Each participant gets a
  clap track; wave_both for explicit cheering, with sound separate from the silent proxy.
kick and stomp use the right leg; kick_left and stomp_left use the left. step_side, step_back and
foot_tap use the left foot. For unsupported actions or fine foot motion, use the closest proxy
blocking and preserve the full intended action in intent for final-video completion.
Beats cover the complete requested performance in order. When the schema uses flat beats and there
are no source cards, use card=0.
For first/then or 먼저/뒤이어/따라 reactions, give the initiator and responder distinct onset beats within the same card, retaining the camera until a requested cut. Preserve explicit final posture changes as actions, not idle.
Use the same beat or matching intervals for explicitly synchronized actions by all participating actors.
weight is relative screen time (positive); seconds=null lets Python allocate the remaining duration
by weight. Set seconds to a number ONLY for timing explicitly requested by the user.
For seconds, copy the exact original duration phrase into timingEvidence.
appearanceDefaults contains sparse subject/attributes records (name/value strings) for explicitly specified
global appearance at the top level. For schema formats that require beat.appearanceDefaults, use [];
beats inherit the opening values. Use appearanceChanges only for explicit user changes; otherwise use [].
Use stable object IDs, consistent attribute names, and only stated facts; assets define unspecified appearance.
Use separate clothing, footwear, accessories, makeup and hair attributes for explicit styling in prose. Untimed wearing states are opening defaults, not dressing actions.
For those defaults copy the user's exact attribute wording without translating or embellishing it. Omit unspecified styling.
An appearanceChanges record additionally needs sourceQuote copied from the explicit change request.
Python establishes opening appearance once, then applies persistent explicit changes; changes override defaults
until explicitly changed again.
Describe appearance only, never identity IDs, voice, posture or movement in these attributes.
An explicitly requested untimed wait also needs its verbatim wait phrase in timingEvidence; otherwise use null.
requirements lists concise explicit constraints with id, kind, sourceQuote copied verbatim from request,
and zero-based beats implementing it, value (framing/transition/action enum or null), subjects (stable IDs).
For a verbatim prohibition of a supported action use value=forbid:<action enum>, list every
affected beat and actor, and omit the prohibited action itself from those beats.
For individual close-ups list a separate camera requirement value=close per speaker. For a cut request
use value=cut. Setting and appearance requirements use value=null.
Classify each authored line from scene context by how its words reach the audience. Use dialogue
only for audible words, including explicitly requested narration or offscreen speech. A speaker-like
label or quotation alone does not authorize speech. Use typed_text for typing or entering words,
screen_text for displayed words, and text_unresolved when the channel is ambiguous. For these text
requirements, set value to the exact words, and sourceQuote to a verbatim span containing both the
words and the surrounding evidence, within one scene. Link the typist or the display object in
subjects and the relevant beat in beats. For dialogue with shared wording, also set value to the
exact words and include the audible delivery evidence. If the same occurrence is explicitly both
said and typed or displayed, record both requirements. Add speak actions only for audible delivery.
Keep screen content as scene text, separate from subtitles and voices.
Include all named performers, sequential acts, required props,
framing and transition instructions. Use [] only when there are no explicit requirements.
Do not write start/end times; Python assigns contiguous intervals starting at 0.
Put all camera settings directly in beat.camera. Never add camera as a subject or as an action row.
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
push and pull translate at fixed focal length. zoom_in and zoom_out change focal length at a fixed position.
Azimuth 0 looks from +Y at the subject's front;
90 looks from +X. With default yaw 0 and no explicit user camera direction, set
azimuth=end_azimuth=0 in every scene and do not use orbit. For rotated subjects,
align the camera with their actual front (azimuth=-yaw), not a fixed world side.
Only explicit user view-angle overrides receive camera.directionEvidence: copy the exact source phrase.
Use null otherwise; Python enforces the shared frontal default.
Elevation is in degrees above the target; use the schema bounds. Use the same camera intent between scene
intervals for continuous shots. camera.transition controls entry into each shot: cut switches
immediately, continuous moves smoothly. Honor explicit cut/fixed-shot-switch requests with cut;
use continuous for explicit continuous movement or when unspecified. locked concerns only
movement WITHIN a shot; it does not prohibit a cut at the start of the shot.
Do not change duration/aspect; those are server-owned inputs.
"""

GEMMA_JSON_MODE = 'gemma_json'
