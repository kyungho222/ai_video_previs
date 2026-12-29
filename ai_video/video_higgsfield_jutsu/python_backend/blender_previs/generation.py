"""Generate and statically check the standalone Blender scene source."""
import ast
import json
import inspect
import re
from functools import lru_cache
from hashlib import sha256
from math import gcd, isqrt

from ..integrations.cloud_python import check_cloud_python_size, pack_cloud_runtime
from ..scene.object_union import build_object_registry
from ..scenario.sessions import ADDITIONAL_REQUIREMENTS, SCENARIO_INTRO
from ..scene.scene_intent import source_scene_sections, source_timing_windows
from .composition import BIND_GENERATED_TARGETS, RECOVER_CAMERA_AIM
from .validation import (
    INVALID_FUNCTION_CALL,
    bind_unassigned_camera_cuts,
    dotted_name,
    normalize_material_factories,
    normalize_scene_calls,
    preserve_bone_midpoint_placement,
    preserve_primitive_meshes,
    preserve_pose_bindings,
    validate_function_calls,
    validate_remote_surface,
)

MODE = 'direct_blender'
ANALYSIS_STAGE = '프리비즈 Blender 상황 분석'
STAGE = '프리비즈 Blender 설계 코드'
ANALYSIS_ATTEMPTS = 2
RENDER_MAX_SIDE = 512
RENDER_MAX_PIXELS = 512 * 288

MISSING_DETAIL_POLICY = """Fill in unspecified production details with specific, physically plausible choices.
Choose starting placement, facing, distances and supports. Connect actions through approach,
contact, release and stable poses where relevant. Assign time to unspecified transitions and keep
the camera framing legible throughout. Use the least disruptive choice that makes the requested
scene work. Keep explicit timing, cast and asset identities, dialogue, and required actions.
For a revision, apply the latest instruction to the affected details and retain compatible
decisions. Ordinary staging choices do not need clarification or an unresolved entry."""

ANALYSIS_INSTRUCTIONS = """Analyze the user's scenario for a Blender previs. Return only a scene analysis in JSON.
Resolve spatial staging and continuity before writing any Blender implementation:
identify the same registered actors and props across scenes, establish their starting placement,
facing, support and visibility, then describe action phases and their start and end states.
For each phase specify the actor, target, movement path, meaningful contact and release, and
what should remain unchanged. For visible actions specify the working joints, support foot
or contact point and the key poses. Keep hand and finger articulation out of action checks.
Plan coarse arm movement and meaningful contact, with simple hands and neutral fingers.
Leave conversational hand gestures, hand hearts and finger choreography for the final video.
For small prop controls, plan the host prop, the holding hand, posture and timed visible state
change or cut. Include the fine operation itself only when the user explicitly requests a
close-up of operating that control. Do not model built-in controls as separate owned props.
Choose a readable palette for the requested outfits, identifying props and setting.
Specify the camera subject, framing, angle, motion and cut timing independently from actor motion.
Classify authored words by scene context in textRequirements. Use dialogue for intentionally audible
words, typed_text for words entered by a character, screen_text for words shown by a device, and
text_unresolved for ambiguity. Use the exact words as value and copy a verbatim sourceQuote that
contains the words and the nearby delivery evidence. Use registered actor or display IDs in subjects
when known. Return [] if there are no authored words. When explicitly both spoken and typed,
record both. Animate speech only for audible dialogue. Keep typing and displayed text visual.
Describe visible acting at dialogue cues while preserving silent intervals. Keep the authored
action order, camera intent and timing. Apply additionalRequirements to the matching existing
sections. Honor supplied sceneWindows; fill gaps with appropriate
continuous staging. When timing is unspecified, allocate it within the requested duration.
Each contiguous phase covers inclusive frames and belongs to one sourceSection, numbered
1 through sourceSectionCount in order. Use 0 when the scenario has no numbered sections.
Start the first phase on frame 1. Each next phase starts one frame after the previous phase ends.
End the last phase on durationSeconds times fps. Cover every source section. In verification describe an observable
condition and when to check it. Use unresolved only for incompatible explicit constraints
or a missing dependency that cannot be substituted without changing the request.
Use concise but concrete descriptions; never output code.""" + '\n\n' + MISSING_DETAIL_POLICY

PHASE_DETAILS = ('staging', 'action', 'camera', 'verification')
PHASE_FRAMES = ('firstFrame', 'lastFrame', 'sourceSection')
ACTION_PROBES = ('stride', 'support', 'gaze', 'contact', 'in_shot')
ACTION_PROBE_GUIDE = """For each phase list actionChecks for its requested physical actions. first/last are inclusive
measurement frames inside that phase. a and b are exact names of visible mesh objects agreed across phases;
prefix character parts with the actor ID, and name the actual support surface rather than a group root.
Use stride(left foot,right foot) during walking, support(foot,path surface) at planted contact,
gaze(head,target) when looking at a visible target, support(pelvis,seat) once seated,
contact(hand,knee) separately on both sides if requested, and in_shot(mesh,'') for each required
subject extremity and prop in a full shot. For static checks use first=last at the intended pose.
Use [] for phases without applicable actions. Never require an invisible sound source as a mesh."""
ANALYSIS_INSTRUCTIONS += '\n' + ACTION_PROBE_GUIDE

ANALYSIS_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['setting', 'continuity', 'phases', 'unresolved', 'textRequirements'],
    'properties': {
        'setting': {'type': 'string'},
        'continuity': {'type': 'string'},
        'phases': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'required': [*PHASE_FRAMES, *PHASE_DETAILS, 'actionChecks'],
            'properties': {
                **{key: {'type': 'integer'} for key in PHASE_FRAMES},
                **{key: {'type': 'string'} for key in PHASE_DETAILS},
                'actionChecks': {'type': 'array', 'items': {
                    'type': 'object', 'additionalProperties': False,
                    'required': ['kind', 'a', 'b', 'first', 'last'],
                    'properties': {'kind': {'type': 'string', 'enum': list(ACTION_PROBES)},
                                   'a': {'type': 'string'}, 'b': {'type': 'string'},
                                   'first': {'type': 'integer'}, 'last': {'type': 'integer'}},
                }},
            },
        }},
        'unresolved': {'type': 'array', 'items': {'type': 'string'}},
        'textRequirements': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'required': ['kind', 'value', 'sourceQuote', 'subjects'],
            'properties': {
                'kind': {'type': 'string', 'enum': ['dialogue', 'typed_text', 'screen_text', 'text_unresolved']},
                'value': {'type': 'string'}, 'sourceQuote': {'type': 'string'},
                'subjects': {'type': 'array', 'items': {'type': 'string'}},
            },
        }},
    },
}
MODEL = 'gemma4-26b-a4b-it'
FPS = 24
TARGET_REPAIRS = 3
MAX_REPAIRS = 5
MAX_REVIEW_IMAGES = 4


class CodeRepairExhausted(ValueError):
    """The latest draft still fails preflight after using the repair budget."""


DIRECT_SCENE_HELPERS = """
import bpy
from mathutils import Vector

def previs_aim(camera, targets, frame):
    scene = bpy.context.scene
    scene.frame_set(frame)
    bpy.context.view_layer.update()
    if not targets or any(obj.type != "MESH" for obj in targets):
        raise ValueError("previs_aim requires visible subject meshes, not rig origins")
    center = sum((obj.matrix_world.translation for obj in targets), Vector()) / len(targets)
    direction = center - camera.matrix_world.translation
    rotation = direction.to_track_quat('-Z', 'Y')
    if camera.parent:
        rotation = (camera.parent.matrix_world @ camera.matrix_parent_inverse).to_quaternion().inverted() @ rotation
    camera.rotation_mode = 'XYZ'
    camera.rotation_euler = rotation.to_euler()
    camera.keyframe_insert(data_path='rotation_euler', frame=frame)
    camera['previs_focus_objects'] = chr(10).join(obj.name for obj in targets)

def previs_shape_section(mesh, sections, squareness):
    # Each section is (normalized height, half-width, half-depth). Keep joint anchors fixed.
    for vertex in mesh.data.vertices:
        x, y, z = vertex.co
        horizontal = (x*x + y*y)**0.5
        if horizontal < 1e-6:
            continue
        for lower, upper in zip(sections, sections[1:]):
            if z <= upper[0]:
                t = (z - lower[0]) / (upper[0] - lower[0])
                width = lower[1] + t * (upper[1] - lower[1])
                depth = lower[2] + t * (upper[2] - lower[2])
                dx, dy = x / horizontal, y / horizontal
                vertex.co.x = width * abs(dx)**squareness * (-1 if dx < 0 else 1)
                vertex.co.y = depth * abs(dy)**squareness * (-1 if dy < 0 else 1)
                break
    mesh.data.update()

def previs_pose_bone(rig, bone_name):
    bone = rig.pose.bones.get(bone_name)
    if bone is None:
        available = ', '.join(rig.pose.bones.keys())[:500]
        raise ValueError(f"Rig {rig.name}: pose bone {bone_name!r} missing. Available bones: {available}")
    return bone

def previs_limb(rig, bone_name, radius, material):
    bpy.context.view_layer.update()
    bone = previs_pose_bone(rig, bone_name)
    start = rig.matrix_world @ bone.head
    end = rig.matrix_world @ bone.tail
    axis = end - start
    bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=10, radius=1, location=(start + end) / 2)
    mesh = bpy.context.object
    previs_shape_section(mesh, ((-1,0,0),(-.93,.78,.8),(-.65,1,1),
                               (.15,.92,.94),(.85,.67,.72),(1,0,0)), .94)
    mesh.scale = (radius, radius, axis.length / 2)
    for face in mesh.data.polygons:
        face.use_smooth = True
    mesh.name = rig.name + '_' + bone_name
    mesh.rotation_euler = axis.to_track_quat('Z', 'Y').to_euler()
    return previs_attach_mesh(mesh, rig, bone_name, material)

def previs_point_bone(rig, bone_name, direction_world, frame):
    bpy.context.scene.frame_set(frame)
    bpy.context.view_layer.update()
    bone = previs_pose_bone(rig, bone_name)
    direction = Vector(direction_world)
    if direction.length < 1e-6:
        raise ValueError("previs_point_bone requires a nonzero world direction")
    basis = rig.matrix_world @ bone.matrix
    local = (basis.to_3x3().inverted() @ direction).normalized()
    current = bone.matrix_basis.to_quaternion()
    turn = Vector((0, 1, 0)).rotation_difference(local)
    rotation = current @ turn
    rotation.make_compatible(current)
    bone.rotation_mode = 'QUATERNION'
    bone.rotation_quaternion = rotation
    bone.keyframe_insert(data_path='rotation_quaternion', frame=frame)
    bpy.context.view_layer.update()

def previs_part(rig, bone_name, label, fraction, offset, radii, material):
    bpy.context.view_layer.update()
    bone = previs_pose_bone(rig, bone_name)
    center = rig.matrix_world @ (bone.head.lerp(bone.tail, fraction) + Vector(offset))
    bpy.ops.mesh.primitive_uv_sphere_add(segments=20, ring_count=12, radius=1, location=center)
    mesh = bpy.context.object
    mesh.name = rig.name + '_' + label
    mesh.rotation_euler = rig.matrix_world.to_quaternion().to_euler()
    role = label.lower().replace('-', '_').split('_')
    if 'head' in role:
        previs_shape_section(mesh, ((-1,0,0),(-.83,.53,.65),(-.43,.80,.87),
                                   (.08,.96,1),(.52,.95,.92),(.82,.70,.68),(1,0,0)), .91)
    elif 'torso' in role or 'chest' in role:
        previs_shape_section(mesh, ((-1,0,0),(-.91,.64,.65),(-.52,.67,.77),
                                   (.28,.88,1),(.68,.98,.88),(.88,.75,.63),(1,0,0)), .76)
    elif 'pelvis' in role or 'hips' in role:
        previs_shape_section(mesh, ((-1,0,0),(-.80,.67,.72),(-.12,.88,1),
                                   (.76,.86,.84),(1,0,0)), .80)
    elif 'neck' in role:
        previs_shape_section(mesh, ((-1,0,0),(-.88,.95,.88),(.66,.72,.78),
                                   (.92,.70,.76),(1,0,0)), .98)
    elif 'hand' in role or 'palm' in role:
        # A spherical hand carries no authored orientation. Align its long axis to the wrist.
        if max(radii) - min(radii) < 1e-6:
            axis = rig.matrix_world.to_3x3() @ (bone.tail - bone.head)
            mesh.rotation_euler = axis.to_track_quat('Z', 'Y').to_euler()
            radii = (radii[0] * .80, radii[1] * .46, radii[2] * 1.22)
        previs_shape_section(mesh, ((-1,0,0),(-.84,.55,.68),(-.27,.95,.94),
                                   (.45,1,1),(.81,.79,.72),(1,0,0)), .75)
    mesh.scale = radii
    for face in mesh.data.polygons:
        face.use_smooth = True
    return previs_attach_mesh(mesh, rig, bone_name, material)

def previs_attach_mesh(mesh, rig, bone_name, material=None):
    if mesh.type != 'MESH':
        raise ValueError(f"previs_attach_mesh expected a mesh, got {mesh.name} ({mesh.type})")
    previs_pose_bone(rig, bone_name)
    if material is not None:
        mesh.data.materials.append(material)
    bpy.context.view_layer.update()
    world = mesh.matrix_world.copy()
    mesh.parent = rig
    mesh.parent_type = 'BONE'
    mesh.parent_bone = bone_name
    bpy.context.view_layer.update()
    mesh.matrix_world = world
    return mesh

"""

INSTRUCTIONS = """Write one complete, standalone Python script for Blender 5.2 headless in Higgsfield
3D Jutsu. Return only Python source. Use import bpy, math and mathutils as needed, with no aliases.
Scene helpers are supplied before your code. Use previs_aim(camera, [visible_mesh, ...], frame)
after keying camera and subject positions at each shot endpoint and movement change. Use unparented cameras.
Use previs_limb(rig, bone_name, radius, material) in Object Mode to create each visible rigid limb
along its bone in the rest pose. Use previs_part(rig, bone_name, label, fraction, offset, radii, material)
for a fitted head, nose, neck, clothed torso, pelvis, hands and feet. Fraction 0..1 anchors along the
bone; offset is in rig space and radii are world metres. Build in neutral pose. For two actors making
contact, stage their roots within arm reach by contact time and frame both contact surfaces. Build a readable human silhouette at shot scale: a rounded head
with a small nose and plain face. Omit eyes, pupils, eye textures and gaze arrows from previs,
including when revising old scripts. Show gaze with head orientation and body facing.
For articulated movement distinguish root travel, torso facing, head turn and limb direction.
Use rigid hands with neutral fingers. Omit conversational hand gestures, hand hearts and finger
choreography. Keep coarse arm movement, prop ownership and required contact poses.
For small controls, preserve the holding hand, posture and screen or cut timing from the analysis.
Show the physical operation only in an explicit close-up of that operation. Use simple contact
and movement of the control on the host prop in that shot.
Use previs_point_bone(rig, bone_name, direction_world, frame) for unconstrained limbs: its vector
aims the bone from joint to tip in world space. Key parent before child, alternate hip/knee and
shoulder/elbow motion during steps and settle on arrival. For interiors build floor and intersecting
walls with thickness, real door/window openings, jambs and reveals at actor scale. Place cameras
in clear space. Use depth appropriate to the requested environment outdoors.
For a rigid human build both arms and legs even in a close shot; animate only the requested side.
Group the armature under the character root only; keep its bone-bound meshes on the armature.
Set pose-bone rotation_mode before keying the matching rotation channel.
Construct the visible body with previs_part and previs_limb. Bone.head on rig.data.bones is
parent-relative; never place a mesh from it as if it were an armature or world position.
For a custom rigid shape attach it to its driving bone with previs_attach_mesh.
Implement every sceneAnalysis actionChecks item with actual visible, animated mesh targets.
Set mesh.name to the exact a/b identifier after creation. For gaze use a head whose local front is -Y.
Build and animate the working joints before placing cameras. Preserve planted feet, load-bearing
surface contact and stopping distance. Aim and frame evaluated geometry at action endpoints.
Use anatomical part labels Head, Neck, Torso, Pelvis, Hand_L, Hand_R, Foot_L and Foot_R.
Build both hands and feet, including the resting side. Use a small nose at the front of the head to show facing.
Build a neck connecting the head to a wider clothed torso, pelvis, distinct hands
at the wrists and feet aligned with the lower legs. Attach those parts so they follow their
own driving bones. Give each requested prop or set piece its defining visible parts and proportions;
for an opening show the frame and opening in the wall plane. Keep these details on the same
object or parent them to the same moving assembly. For a two-shot, pass both visible upper-body meshes. Do not target rig origins. Attach head and torso to their respective bones. Animate pose bones
for head turns and reaches. For a contact, key the reaching hand at its partner's evaluated world
position and hold it there for the requested interval. A CHECK marker only labels the event.
Reuse the actual names returned when creating bones on each rig for all later posing and attachments. Keep material slots on meshes. Omit the optional attachment material to keep the mesh material. Do not redefine these helpers. Define any other geometry and posing functions you need. Where sceneAnalysis is provided, use its validated staging, camera,
phase frames and verification conditions. When analysisIssue or analysisDraft is supplied,
repair the indicated gaps while writing the script. Preserve usable draft details that agree
with the scenario and choose concrete staging for every missing phase. With no usable draft,
derive the complete scene from the scenario. Implement the full duration and mark verification
frames for the server's still-frame review. For a user revision, treat previousScript as the implementation
to revise. Apply latestRevision to the relevant portions of the code and preserve unrelated
working geometry, action and camera choices. Return the complete standalone script.

Assign location, scale, dimensions and rotation_euler as three components (x, y, z). For uniform scale use (s, s, s); for a single Euler axis set rotation_euler[index].
Import bpy explicitly and call your scene-building function at module level, for example build_scene().
Do not use an if __name__ == "__main__" guard. Start by selecting and deleting objects, and clear
scene.timeline_markers. Rebuild the full scene on every revision. Use named entities at metre scale.
Build each character and prop once, and keep
its identity and dimensions across shots. Use the supplied object IDs for their root objects via
root["previs_entity_id"], and set root["previs_character"] = True for each character. Parent the
character's geometry to that root so downstream camera references can recognize it.
Use bracket syntax for these IDs, e.g. root["previs_entity_id"] = entity_id. Link objects created
by bpy.data.objects.new exactly once. Objects created by bpy.ops.object.camera_add or light_add
are already linked; retrieve bpy.context.object and use it directly.
Keep the mesh created by each primitive operator on the same object that receives material,
parenting and keyframes. Reuse that object directly. Never assign an empty mesh or a vertex-only
placeholder to a visible primitive. For a separate copy, use source.data.copy(); from_pydata
requires numeric vertex coordinates and vertex-index sequences, not Blender RNA collections.
Build editable recognizably human figures with a torso,
pelvis, head and connected limbs, and furniture with physically usable seats and surfaces.
Use consistent body proportions and readable colors for skin, costume, key props and environment.
Assign flat RGBA colors to Material.diffuse_color for Workbench and match the Principled Base Color
if using nodes. Pass RGBA values to color setters. If a mesh already has a selected Material,
append it directly to mesh.data.materials. The preview and final MP4 use BLENDER_WORKBENCH.

Use a parent hierarchy or connected segments with fixed lengths and coherently moving endpoints.
Build the visible upper arms, forearms, hands, thighs, shins and feet. If using an armature,
bind the visible meshes through bone parenting or weighted Armature modifiers. If a primitive
is placed at a rig-space midpoint before parenting it to a bone, preserve its world transform
across parenting so the rest bone transform is not applied twice. Adding a modifier
alone does not bind geometry: assign vertices to groups named for the driving bones and verify
the mesh follows the posed joint. For a wave, animate
the shoulder lift, elbow bend and hand swing, then settle. For walking, use alternating hip, knee
and ankle poses, keeping each support foot planted while advancing the pelvis. Key pose changes
on the rendered geometry or its driving joints, including a transition into and out of the action.
For sitting use the actual seat position and place the pelvis, knees and feet together, then
hold the seated state. For a reach, grip or release, use the evaluated hand and prop geometry.
Animate the same object through approach, contact, action and release, with a clear world-space
contact at the specified frame. Keep a stationary object's scale and dimensions constant.
After scene.frame_set(frame) and a view layer update, use evaluated world transforms for
contact and camera targets. Convert between world and local space with matrix transforms.
Convert tuples to Vector before vector arithmetic.
Use obj["key"] for custom properties. Key supported transforms with keyframe_insert; do not key
parenting or inspect animation_data, actions or curves.

Set frame_start=1, frame_end=durationSeconds*fps, frame_step=1, fps and fps_base=1.0.
Use renderResolution [width, height] exactly as supplied. The server applies these dimensions
at 100 percent before validating or rendering. Keep the requested shot windows.
For each camera, aim -Z toward the posed
subject with direction.to_track_quat('-Z','Y'). Recompute the aim from that key's camera position
during movement. For example, set rotation_euler from
(target_world - camera_world).to_track_quat('-Z', 'Y').to_euler(). Check the shot at its
start, midpoint and end with the actor posed. Show both faces in a dialogue two-shot unless the scenario calls for an
intentional crop. Bind a camera marker for the opening shot at frame 1 and one for each subsequent
cut at its first incoming frame. Create the camera first, then use
marker = scene.timeline_markers.new('CUT_SHOT', frame=shot_start)
followed immediately by marker.camera = shot_camera. A marker name alone never switches cameras.
A source phase can contain multiple shots. If the user asks to alternate distinct close-up
subjects, create separate camera shots within that phase, each focused on the mesh visible in
that shot. Use simultaneous targets only for a framing that should show them together.
After creating every camera and marker, set the opening camera
as scene.camera and evaluate frame 1. Set camera["previs_focus_objects"] to
newline-separated actual Blender object names taken from the mesh objects' .name values after
creating them. For a face or hand use the rendered part, not its bone name; do not reconstruct
its name from a role or drop a generated prefix. Return these mesh objects from the rig builder
when the camera builder needs them. For a face or upper-body view use actual head mesh
names, and for a prop insert use the prop name. Evaluate the incoming frame with scene.frame_set
and bpy.context.view_layer.update, then aim at the selected meshes' evaluated world positions. Use an empty string for an intentional empty view.
Check actor entrances at the incoming cut and through the shot using the posed positions. Aim the
camera or stage the approach so the planned visible actors remain in frame. Keep foreground objects
out of the sightline to required faces, hands and contact points unless the user requests occlusion.
Add camera-free timeline markers with names beginning "CHECK:" on the key visible moments of
important actions (e.g. seat contact, hand-off or a look) for still-frame review.
For a visible articulated action add two or three markers named "CHECK:MOTION|MeshName|action-id"
at distinct poses. Use the exact name of the rendered hand or foot mesh, or the deforming mesh
for a skinned character. Give each action interval its own ID and use the same ID across its samples.

Use mesh primitive operators and bpy data APIs for meshes, armatures, camera, materials and
lighting. Allowed object operators are select_all, delete, mode_set, armature_add,
transform_apply, camera_add and light_add. Use bpy.ops.object.camera_add(...) and
bpy.ops.object.light_add(type='SUN', ...) or bpy.data.lights.new(name='Dawn', type='SUN')
with the intended POINT, SUN, SPOT or AREA type supplied at creation. For lighting changes,
keyframe energy and color on the existing light or use separately created lights of each type.
Do not assign an object type on a camera or light Object. Create and clear markers through bpy.context.scene.timeline_markers.
Use obj.parent = parent to set object parenting. Object.children is read-only; link only to a
collection's objects. To create bones, add them to armature_data.edit_bones in Edit Mode and
exit with bpy.ops.object.mode_set(mode='OBJECT'); no armature selection operator is needed.
Only import bpy, mathutils or math. Set result to a dictionary directly if reporting an inventory.
Filter scene objects using direct type comparisons such as obj.type == 'MESH'.
Do not use external files or assets, network, shell commands, dynamic execution, render operations
or artifact publication. You may assign a concise JSON-serializable inventory to the top-level result.
Use short functions and plain Python expressions. Check that every block ends with complete
statements, balanced delimiters and consistent indentation. Return only the standalone Python
script. Check every call to a function you define against its signature, including required arguments.
Visualize acting cues as requested and preserve all speech and audio requirements in the scenario.""" + '\n\n' + MISSING_DETAIL_POLICY
FENCE = re.compile(r'```(?:python|py)?[ \t]*\r?\n(.*?)\r?\n```', re.IGNORECASE | re.DOTALL)
UNSUPPORTED_IMPORT = 'Blender 설계 코드에 허용되지 않은 모듈이 포함되어 있습니다.'
MISSING_BPY = 'Blender 설계 코드에 import bpy가 필요합니다.'
UNCHANGED_REPAIR = '이전 Blender 코드와 동일한 보정 결과'


class ScriptSyntaxError(ValueError):
    def __init__(self, error):
        line = error.lineno or 1
        column = error.offset or 1
        self.location = {'line': line, 'column': column, 'sourceLine': (error.text or '').rstrip()[:320]}
        reason = ' '.join(error.msg.split())[:180]
        super().__init__(f'Blender 설계 코드의 Python 문법 오류 · {line}행 {column}열 · {reason}')


def extract_script(response):
    if response.get('status') not in (None, 'completed'):
        raise ValueError('Blender 설계 코드 응답이 완료되지 않았습니다.')
    parts = [part for item in response.get('output', ()) for part in item.get('content', ())]
    if any(part.get('type') == 'refusal' for part in parts):
        raise ValueError('채팅 모델이 Blender 설계 코드 생성을 거절했습니다.')
    source = (response.get('output_text') or ''.join(
        part.get('text', '') for part in parts if part.get('type') == 'output_text'
    )).strip()
    fenced = FENCE.fullmatch(source)
    if fenced:
        source = fenced.group(1).strip()
    if not source:
        raise ValueError('채팅 모델이 Blender 설계 코드를 반환하지 않았습니다.')
    source += '\n'
    check_cloud_python_size(source)
    try:
        tree = ast.parse(source, filename='previs.py')
        compile(tree, 'previs.py', 'exec')
    except SyntaxError as error:
        raise ScriptSyntaxError(error) from None
    except (ValueError, RecursionError) as error:
        raise ValueError(f'Blender 설계 코드의 Python 문법 오류 · {type(error).__name__}') from None
    allowed = {'bpy', 'mathutils', 'math'}
    import_locations = [
        (alias.name, node.lineno) for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    ]
    import_locations.extend(
        (node.module if not node.level else None, node.lineno)
        for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    )
    invalid = [(module, line) for module, line in import_locations if module not in allowed]
    issues = []
    if invalid:
        details = ', '.join(f'{(module or "상대 import")[:80]} ({line}행)' for module, line in invalid[:3])
        issues.append(f'{UNSUPPORTED_IMPORT} · {details}')
    calls_changed = normalize_scene_calls(tree)
    if calls_changed:
        ast.fix_missing_locations(tree)
    if not any(module == 'bpy' for module, _ in import_locations):
        issues.append(MISSING_BPY)
    for validate in (validate_remote_surface, validate_function_calls):
        try:
            validate(tree)
        except ValueError as error:
            issues.append(str(error))
    if issues:
        try:
            checked_scene_helpers(ast.unparse(tree) if calls_changed else source)
        except ValueError as error:
            issues.append(str(error))
        raise ValueError('\n'.join(issues))
    materials_changed = normalize_material_factories(tree)
    meshes_changed = preserve_primitive_meshes(tree)
    bone_placement_changed = preserve_bone_midpoint_placement(tree)
    pose_changed = preserve_pose_bindings(tree)
    cuts_changed = bind_unassigned_camera_cuts(tree)
    if calls_changed or materials_changed or meshes_changed or bone_placement_changed or pose_changed or cuts_changed:
        ast.fix_missing_locations(tree)
        validate_remote_surface(tree)
        compile(tree, 'previs.py', 'exec')
        source = ast.unparse(tree) + '\n'
        check_cloud_python_size(source)
    return source


HELPER_CONTRACT_ERROR = 'Blender 공통 함수 적용 누락'


def use_supplied_scene_helpers(source):
    tree = ast.parse(source)
    signatures = {
        node.name: inspect.Signature([
            inspect.Parameter(arg.arg, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                              default=None if index >= len(node.args.args) - len(node.args.defaults) else inspect.Parameter.empty)
            for index, arg in enumerate(node.args.args)
        ])
        for node in ast.parse(DIRECT_SCENE_HELPERS).body if isinstance(node, ast.FunctionDef)
    }

    class RemoveDuplicateHelpers(ast.NodeTransformer):
        changed = False

        def visit_FunctionDef(self, node):
            if node.name in signatures:
                self.changed = True
                return ast.copy_location(ast.Pass(), node)
            return self.generic_visit(node)

    issues = []
    normalizer = RemoveDuplicateHelpers()
    normalizer.visit(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        signature = signatures.get(node.func.id)
        if signature is None:
            continue
        try:
            if any(isinstance(arg, ast.Starred) for arg in node.args) or any(
                kw.arg is None for kw in node.keywords
            ):
                raise TypeError('use explicit arguments')
            signature.bind(*node.args, **{kw.arg: kw.value for kw in node.keywords})
        except TypeError as error:
            issues.append(f'{HELPER_CONTRACT_ERROR} · {node.lineno}행 · {node.func.id}{signature} · {error}')
    if issues:
        raise ValueError('\n'.join(issues))
    return ast.unparse(tree) + '\n' if normalizer.changed else source


VECTOR_ARITY_ERROR = 'Blender 3축 속성 길이 오류'


def validate_vector_assignment(node):
    if not isinstance(node.value, (ast.Tuple, ast.List)):
        return
    elements = node.value.elts
    if len(elements) == 3 or any(isinstance(item, ast.Starred) for item in elements):
        return
    for target in node.targets:
        if isinstance(target, ast.Attribute) and target.attr in {'location', 'dimensions', 'scale', 'rotation_euler'}:
            raise ValueError(f'{VECTOR_ARITY_ERROR} · {target.lineno}행 · {ast.unparse(target)} · '
                             f'필요 3개, 입력 {len(elements)}개. Supply (x, y, z) or assign one axis by index.')


def validate_scene_helpers(tree):
    """Check the direct generator's camera and rigid skeleton implementation before submission."""
    issues = []
    required = set()
    called = set()
    reserved = {'previs_aim', 'previs_limb', 'previs_part', 'previs_attach_mesh', 'previs_point_bone'}
    human = False
    articulated = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == 'bones':
            articulated |= isinstance(node.value, ast.Attribute) and node.value.attr == 'pose'
        if isinstance(node, ast.Assign):
            try:
                validate_vector_assignment(node)
            except ValueError as error:
                issues.append(str(error))
            if isinstance(node.value, ast.Constant) and node.value.value is True:
                human |= any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                             and t.slice.value == 'previs_character' for t in node.targets)
        if isinstance(node, ast.FunctionDef) and node.name in reserved:
            raise ValueError(f'{HELPER_CONTRACT_ERROR} · use the supplied {node.name} without redefining it')
        if isinstance(node, ast.Call):
            name = dotted_name(node.func)
            if name in reserved:
                called.add(name)
            elif name in ('bpy.data.cameras.new', 'bpy.ops.object.camera_add'):
                required.add('previs_aim')
    # A bone may carry a fixed-size accessory. Geometry dimensions alone cannot
    # identify a limb; enforce the articulated-character contract below instead.
    if human and articulated:
        missing = {'previs_part', 'previs_limb'} - called
        if missing:
            issues.append(f'{HELPER_CONTRACT_ERROR} · articulated human missing {", ".join(sorted(missing))}. '
                             'Build the head, torso and hands with previs_part and both arms and legs with '
                             'previs_limb on their own pose bones. Replace root-parented body spheres. '
                             'Preserve entity IDs, shot targets and motion marker names.')
    if required - called:
        # An exact focus declaration can be resolved after Gemma constructs and names the meshes.
        if any(isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
               and isinstance(n.slice, ast.Constant) and n.slice.value == 'previs_focus_objects'
               for n in ast.walk(tree)):
            if issues:
                raise ValueError('\n'.join(issues))
            return True
        issues.append(f'{HELPER_CONTRACT_ERROR} · call previs_aim(camera, visible_meshes, frame) '
                         'at each shot and movement key using evaluated subject meshes, or declare each shot camera target via '
                         'camera["previs_focus_objects"] = subject_mesh.name. Use the mesh created for that shot.')
    if issues:
        raise ValueError('\n'.join(issues))
    return False


def checked_scene_helpers(source):
    issues = []
    try:
        source = use_supplied_scene_helpers(source)
    except ValueError as error:
        issues.append(str(error))
    try:
        recover_aim = validate_scene_helpers(ast.parse(source))
    except ValueError as error:
        issues.append(str(error))
    if issues:
        raise ValueError('\n'.join(issues))
    return source, recover_aim


def claim_code_repair(job, emit, reason, limit=MAX_REPAIRS):
    used = job.get('directBlenderRepairCount', int(bool(job.get('directBlenderRepairUsed'))))
    if used >= limit:
        emit('log', f'[previs-blender-script] 코드 보정 한도 소진 · {used}/{limit}회 · {reason}')
        return False
    job['directBlenderRepairCount'] = used + 1
    emit('checkpoint', None)
    emit('log', f'[previs-blender-script] 코드 보정 {used + 1}/{limit}회 · {reason}')
    return True


def limit_review_images(parts):
    """Keep each selected frame with its preceding label within Gemma's image limit."""
    image_positions = [index for index, part in enumerate(parts) if part['type'] == 'input_image']
    if not image_positions:
        return parts[:0]
    last_image = image_positions[min(len(image_positions), MAX_REVIEW_IMAGES) - 1]
    return parts[:last_image + 1]


def render_resolution(aspect):
    width, height = map(int, aspect.split(':'))
    divisor = gcd(width, height)
    width, height = width // divisor, height // divisor
    scale = min(RENDER_MAX_SIDE // max(width, height), isqrt(RENDER_MAX_PIXELS // (width * height)))
    scale -= scale % 2  # H.264 requires even dimensions.
    return [width * scale, height * scale]


def _scene_plan_source(scenario):
    sections = source_scene_sections(scenario)
    if sections:
        return scenario, sections, ''
    original, marker, revision = scenario.replace('\r\n', '\n').partition(ADDITIONAL_REQUIREMENTS)
    if not marker:
        return scenario, sections, ''
    base_sections = source_scene_sections(original)
    revision_sections = source_scene_sections(revision)
    if not base_sections or [row['heading'] for row in base_sections] != [
        row['heading'] for row in revision_sections
    ]:
        return scenario, sections, ''
    original_title = original.split(base_sections[0]['heading'], 1)[0].removeprefix(SCENARIO_INTRO).strip()
    revision_title = revision.split(revision_sections[0]['heading'], 1)[0].strip()
    echoed = revision_title == original_title and all(
        (base['text'].strip() + '\n\n').startswith(updated['text'].strip() + '\n\n')
        for base, updated in zip(base_sections, revision_sections, strict=True)
    )
    timed_sections = [
        updated if updated['range'] is not None else base
        for base, updated in zip(base_sections, revision_sections, strict=True)
    ]
    return original, timed_sections, '' if echoed else revision.strip()


def scene_input(job):
    baseline = job.get('baseSnapshot') or {}
    scenario = job.get('scenePrompt') or job['request']
    duration = job['duration']
    plan_source, sections, requirements = _scene_plan_source(scenario)
    payload = {'scenario': plan_source, 'durationSeconds': duration, 'aspect': job['aspect'], 'fps': FPS,
               'renderResolution': render_resolution(job['aspect'])}
    if requirements:
        payload['additionalRequirements'] = requirements
    if 'objectRegistry' not in job:
        job['objectRegistry'] = build_object_registry(
            scenario, assets=job.get('previsCharacterAssets') or (), confirmed_cast=job.get('previsCast', ()),
            fixed_cast=bool((job.get('movieProductionContext') or {}).get('sceneCastConfirmed')))
    payload['registeredObjects'] = [
        {key: row[key] for key in ('id', 'label', 'kind', 'role') if row.get(key) is not None}
        for row in job['objectRegistry']['objects'] if row.get('required')
    ]
    if context := job.get('movieProductionContext'):
        from ..movie_production import previs_movie_direction
        payload.update(previs_movie_direction(context, job['objectRegistry']['objects']))
    payload['sourceSectionCount'] = len(sections)
    windows = source_timing_windows(sections)
    frame_ranges = [(round(start * FPS) + 1, round(end * FPS))
                    for start, end in (window['interval'] for window in windows)]
    if (frame_ranges and windows[-1]['interval'][1] <= duration
            and all(start <= end for start, end in frame_ranges)):
        payload['sceneWindows'] = [{'section': index, 'firstFrame': start, 'lastFrame': end}
                                   for index, (start, end) in enumerate(frame_ranges, start=1)]
    if baseline.get('blenderScript'):
        payload['latestRevision'] = job['request']
        previous = (baseline.get('directBlenderAnalysis') or {}).get('plan')
        if previous:
            payload['previousAnalysis'] = previous
    return payload


def validate_analysis(analysis, payload):
    def nonempty(value):
        return isinstance(value, str) and bool(value.strip())

    if not isinstance(analysis, dict) or not all(nonempty(analysis.get(key)) for key in ('setting', 'continuity')):
        raise ValueError('공간 설정 또는 전체 연속성 설명 누락')
    if analysis.get('unresolved') != []:
        raise ValueError('미해결 연출 조건이 남아 있습니다.')
    phases = analysis.get('phases')
    if not isinstance(phases, list) or not phases:
        raise ValueError('행동 및 카메라 구간 누락')
    final_frame = payload['durationSeconds'] * payload['fps']
    for index, phase in enumerate(phases, 1):
        if (not isinstance(phase, dict) or any(type(phase.get(key)) is not int for key in PHASE_FRAMES)
                or not all(nonempty(phase.get(key)) for key in PHASE_DETAILS)):
            raise ValueError(f'구간 {index}의 프레임 또는 연출 정보 누락')
    if phases[0]['firstFrame'] == 0:
        if phases[-1]['lastFrame'] == final_frame - 1:
            phases = [dict(p, firstFrame=p['firstFrame'] + 1, lastFrame=p['lastFrame'] + 1)
                      for p in phases]
        elif phases[-1]['lastFrame'] == final_frame and phases[0]['lastFrame'] >= 1:
            phases = [dict(phases[0], firstFrame=1), *phases[1:]]
        if analysis['phases'][-1]['lastFrame'] == final_frame - 1:
            for phase in phases:
                if isinstance(phase.get('actionChecks'), list):
                    phase['actionChecks'] = [
                        dict(c, first=c['first'] + 1, last=c['last'] + 1)
                        if isinstance(c, dict) and all(type(c.get(k)) is int for k in ('first', 'last')) else c
                        for c in phase['actionChecks']]
        analysis = dict(analysis, phases=phases)
    next_frame = 1
    used_sections = []
    for index, phase in enumerate(phases, 1):
        first, last, section = (phase[key] for key in PHASE_FRAMES)
        if first != next_frame or not first <= last <= final_frame:
            raise ValueError(f'구간 {index}의 프레임 범위 불연속 또는 초과 · 반환 {first}~{last} · 다음 프레임 {next_frame} · 전체 1~{final_frame}')
        checks = phase.get('actionChecks', [])
        if not isinstance(checks, list) or len(checks) > 32:
            raise ValueError(f'구간 {index}의 동작 측정 목록 오류')
        for check in checks:
            if (not isinstance(check, dict) or check.get('kind') not in ACTION_PROBES
                    or not nonempty(check.get('a')) or not isinstance(check.get('b'), str)
                    or (check['kind'] != 'in_shot' and (not nonempty(check['b']) or check['a'] == check['b']))
                    or any(type(check.get(k)) is not int for k in ('first', 'last'))
                    or not first <= check['first'] <= check['last'] <= last
                    or (check['kind'] == 'stride' and check['first'] == check['last'])):
                raise ValueError(f'구간 {index}의 동작 측정 대상 또는 프레임 오류')
        next_frame = last + 1
        if not used_sections or used_sections[-1] != section:
            used_sections.append(section)
    if next_frame != final_frame + 1:
        raise ValueError(f'전체 영상의 종료 프레임 누락 · 기대 {final_frame}')
    count = payload['sourceSectionCount']
    if used_sections != (list(range(1, count + 1)) if count else [0]):
        raise ValueError('시나리오 씬 누락 또는 순서 불일치')
    for window in payload.get('sceneWindows', ()):
        matching = [phase for phase in phases if phase['sourceSection'] == window['section']]
        if matching[0]['firstFrame'] != window['firstFrame'] or matching[-1]['lastFrame'] < window['lastFrame']:
            raise ValueError(f"시나리오 씬 {window['section']}의 지정 프레임 범위 불일치")
    return analysis


def usable_analysis_draft(raw):
    """Keep complete leading JSON fields when the model truncates a later field."""
    decoder = json.JSONDecoder()
    rest = raw.lstrip()
    if not rest.startswith('{'):
        return raw[:12000]
    rest = rest[1:].lstrip()
    fields = {}
    try:
        while rest:
            key, end = decoder.raw_decode(rest)
            rest = rest[end:].lstrip()
            if not isinstance(key, str) or not rest.startswith(':'):
                break
            value, end = decoder.raw_decode(rest[1:].lstrip())
            fields[key] = value
            # Continue from the same string used by raw_decode.
            rest = rest[1:].lstrip()[end:].lstrip()
            if not rest.startswith(','):
                break
            rest = rest[1:].lstrip()
    except ValueError:
        pass
    return fields or raw[:12000]


async def analyze_scene(request, job, emit, payload):
    body = {
        'model': job['chatModel'], 'instructions': ANALYSIS_INSTRUCTIONS,
        'input': [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
        'text': {'format': {'type': 'json_schema', 'name': 'direct_blender_analysis',
                            'strict': True, 'schema': ANALYSIS_SCHEMA}},
        'max_output_tokens': 6000,
    }
    state = job['directBlenderAnalysis'] = {'status': 'requested'}
    for attempt in range(1, ANALYSIS_ATTEMPTS + 1):
        state.update(attempts=attempt)
        emit('checkpoint', None)
        emit('log', f'[previs-blender-script] Blender 상황 분석 {attempt}/{ANALYSIS_ATTEMPTS}회')
        try:
            response = await request('responses', body, stage_label=ANALYSIS_STAGE)
        except (RuntimeError, ValueError):
            state.update(status='incomplete', issue='상황 분석 모델 호출 실패')
            emit('checkpoint', None)
            emit('log', '[previs-blender-script] 상황 분석 모델 호출 실패 · 코드 작성 경로로 계속 진행')
            return
        parts = [part for item in response.get('output', ()) for part in item.get('content', ())]
        if any(part.get('type') == 'refusal' for part in parts):
            state.update(status='failed', issue='채팅 모델이 상황 분석을 거절했습니다.')
            emit('checkpoint', None)
            raise ValueError(state['issue'])
        raw = response.get('output_text') or ''.join(
            part.get('text', '') for part in parts if part.get('type') == 'output_text'
        )
        candidate = response.get('structuredContent')
        try:
            if response.get('status') not in (None, 'completed'):
                raise ValueError('응답이 완료되지 않았습니다.')
            if candidate is None:
                candidate = json.loads(raw)
            plan = validate_analysis(candidate, payload)
        except ValueError as error:
            issue = 'JSON 형식 불일치' if isinstance(error, json.JSONDecodeError) else str(error)
            state.update(status='incomplete', issue=issue)
            draft = candidate if candidate is not None else usable_analysis_draft(raw)
            if draft and (isinstance(draft, dict) or not isinstance(state.get('draft'), dict)):
                state.update(draft=draft, draftIssue=issue)
            emit('checkpoint', None)
            emit('log', f'[previs-blender-script] Blender 상황 분석 미완료 · {issue}')
            body['input'][1:] = [{'role': 'user', 'content': json.dumps({
                'validationIssue': issue,
                'previousAnalysis': state.get('draft'),
                'request': 'Fill any missing staging decisions yourself and return the complete corrected scene analysis.',
            }, ensure_ascii=False)}]
            continue
        state.update(status='completed', plan=plan, model=response.get('model') or job['chatModel'])
        if plan is not candidate:
            state['frameNormalization'] = {'firstFrameBefore': 0, 'firstFrameAfter': 1}
            emit('log', '[previs-blender-script] 상황 분석 프레임 보정 · 0 시작을 1 시작으로 변환')
        state.pop('issue', None)
        emit('checkpoint', None)
        emit('log', f"[previs-blender-script] 상황 분석 완료 · 연출 구간 {len(plan['phases'])}개")
        return plan
    emit('log', '[previs-blender-script] 상황 분석 미완료 · 원문과 가용 분석으로 코드 작성 진행')
    return None


def locate_blender_writes(source, label):
    """Keep the innermost failing setter or Blender operator visible in remote errors."""
    class LocateWrites(ast.NodeTransformer):
        def generic_visit(self, node):
            node = super().generic_visit(node)
            if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.Return)):
                return node
            writes = any(isinstance(item, (ast.Attribute, ast.Subscript)) and isinstance(item.ctx, ast.Store)
                         for item in ast.walk(node))
            operator = any(isinstance(item, ast.Call) and dotted_name(item.func).startswith('bpy.ops.')
                           for item in ast.walk(node))
            if not (writes or operator):
                return node
            location = f"{label} line {node.lineno}: {ast.unparse(node)[:180]}"
            guard = ast.parse(
                "try:\n pass\nexcept (TypeError, ValueError) as _previs_error:\n"
                " if 'should contain' in str(_previs_error) and ' | ' not in str(_previs_error):\n"
                "  _previs_error.args = (str(_previs_error) + ' | ' + " + repr(location) + ",)\n"
                " raise"
            ).body[0]
            guard.body = [node]
            return guard

    return ast.unparse(LocateWrites().visit(ast.parse(source))) + '\n'


@lru_cache(maxsize=1)
def direct_scene_helpers():
    return locate_blender_writes(DIRECT_SCENE_HELPERS, 'helper')


def prepare_direct_submission(code):
    helpers = direct_scene_helpers()
    if not code.startswith(helpers):
        return code
    return pack_cloud_runtime(helpers, code[len(helpers):], preserve_entry_lines=True)


async def generate_script(request, job, emit, *, repair=None, images=(), repair_limit=MAX_REPAIRS):
    images = limit_review_images(images)
    payload = scene_input(job)
    analysis = job.get('directBlenderAnalysis') or {}
    if analysis.get('status') not in ('completed', 'incomplete'):
        await analyze_scene(request, job, emit, payload)
        analysis = job['directBlenderAnalysis']
    if analysis.get('status') == 'completed':
        payload['sceneAnalysis'] = validate_analysis(analysis['plan'], payload)
    else:
        payload['analysisDraft'] = analysis.get('draft')
        payload['analysisIssue'] = analysis.get('draftIssue') or analysis.get('issue')
    if repair is None:
        phases = payload.get('sceneAnalysis', {}).get('phases', [])
        unmeasured = [f"{i}구간({p['firstFrame']}~{p['lastFrame']}프레임)"
                      for i, p in enumerate(phases, 1) if not p.get('actionChecks')]
        if unmeasured:
            emit('log', '[previs-blender-script] 설계에 동작 측정 항목 없음 · ' + ', '.join(unmeasured))
    baseline = job.get('baseSnapshot') or {}
    if repair is None:
        if baseline.get('blenderScript'):
            payload['previousScript'] = baseline['blenderScript']['code']
        emit('log', '[previs-blender-script] Blender 코드 작성 요청')
    author_model = job['chatModel']
    if repair is not None:
        author_model = job['blenderScript'].get('requestedModel') or author_model
        job['repairModel'] = author_model
        emit('log', f'[previs-blender-script] 실측 오류 수정 요청 · 코드 작성 모델 {author_model}')
    body = {
        'model': author_model,
        'instructions': INSTRUCTIONS,
        'input': [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
        'max_output_tokens': 10000,
    }
    def add_correction(correction):
        correction['priority'] = (
            'First satisfy mandatory checks: valid Python, permitted APIs and helper signatures, '
            'an executable scene with visible geometry, active camera, frame timing and render settings. '
            'Then address the requested physical actions and finally composition or visual refinements.'
        )
        if repair is not None:
            correction.setdefault('remoteError', repair)
        message = json.dumps(correction, ensure_ascii=False)
        content = [{'type': 'input_text', 'text': message}, *images] if images else message
        body['input'][1:] = [{'role': 'user', 'content': content}]

    submitted_tree = None
    if repair is not None:
        previous_source = job['blenderScript'].get('generatedCode') or job['blenderScript']['code']
        submitted_tree = ast.dump(ast.parse(previous_source))
        add_correction({
            'remoteError': repair, 'previousSource': previous_source,
            'request': 'Correct the measured issue while preserving valid entity IDs, poses, phase timing, contacts and shots. Return complete Blender 5.2 Python source.',
        })
    syntax_failures = 0
    while True:
        attempt = job.get('directBlenderRepairCount', 0)
        try:
            response = await request('responses', body, stage_label=STAGE)
        except Exception as error:
            emit('log', f'[previs-blender-script] 코드 응답 수신 실패 · 보정 횟수 {attempt} · {type(error).__name__}')
            raise
        check_stage = '코드 응답'
        try:
            source = extract_script(response)
            check_stage = '공통 함수 검사'
            source, recover_aim = checked_scene_helpers(source)
            if submitted_tree is not None and ast.dump(ast.parse(source)) == submitted_tree:
                raise ValueError(f'{UNCHANGED_REPAIR} · 기존 실행 오류: {repair}')
            break
        except ValueError as error:
            diagnostic = str(error)
            if not any(reason in diagnostic for reason in (
                '허용되지 않는 구문', 'Python 문법 오류', MISSING_BPY, UNSUPPORTED_IMPORT,
                INVALID_FUNCTION_CALL, UNCHANGED_REPAIR, HELPER_CONTRACT_ERROR, VECTOR_ARITY_ERROR,
            )):
                emit('log', f'[previs-blender-script] {check_stage} 실패 · 보정 횟수 {attempt} · {diagnostic}')
                raise
            if not claim_code_repair(job, emit, '코드 검사 · ' + diagnostic, repair_limit):
                raise CodeRepairExhausted(diagnostic) from error
            candidate = response.get('output_text') or ''.join(
                part.get('text', '') for item in response.get('output', ())
                for part in item.get('content', ()) if part.get('type') == 'output_text'
            )
            correction = {'validatorError': diagnostic, 'previousSource': candidate,
                          'request': 'Correct each reported call or validation issue in the source. Return the complete corrected Python source.'}
            syntax_failures = syntax_failures + 1 if isinstance(error, ScriptSyntaxError) else 0
            if syntax_failures >= 2:
                correction.pop('previousSource')
                correction['request'] = (
                    'Write a fresh, complete Python script from the supplied scenario and scene analysis. '
                    'Preserve the same entities, timing, actions and camera intent. Use simple, small functions.'
                )
                syntax_failures = 0
                emit('log', '[previs-blender-script] 문법 오류 연속 발생 · 기존 장면 설계로 새 코드 작성')
            elif isinstance(error, ScriptSyntaxError):
                correction['syntaxLocation'] = error.location
                correction['request'] = (
                    'Fix the syntax error at the reported location and check the surrounding statement. '
                    'Preserve unrelated staging and return the complete corrected Python script.'
                )
            if repair is not None:
                correction['remoteError'] = repair
            add_correction(correction)
    width, height = payload['renderResolution']
    uses_helpers = any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                       and node.func.id in ('previs_aim', 'previs_limb', 'previs_part', 'previs_attach_mesh', 'previs_point_bone')
                       for node in ast.walk(ast.parse(source)))
    helpers = direct_scene_helpers() if uses_helpers or recover_aim else ''
    code = helpers + locate_blender_writes(source, 'generatedCode') + (
        f"\nbpy.context.scene.render.resolution_x = {width}\n"
        f"bpy.context.scene.render.resolution_y = {height}\n"
        "bpy.context.scene.render.resolution_percentage = 100\n"
    )
    code += BIND_GENERATED_TARGETS
    if recover_aim:
        code += RECOVER_CAMERA_AIM
        emit('log', '[previs-blender-script] 카메라 조준 함수 누락 · 생성된 샷별 대상과 구도 확인 후 복원')
    check_cloud_python_size(prepare_direct_submission(code))
    encoded = code.encode('utf-8')
    script = {'name': 'previs-' + job['id'] + '.py', 'bytes': len(encoded),
              'sha256': sha256(encoded).hexdigest(), 'status': 'syntax_checked',
              'model': response.get('model') or author_model, 'requestedModel': author_model}
    job['blenderScript'] = {**script, 'code': code, 'generatedCode': source}
    emit('checkpoint', None)
    emit('log', f"[previs-blender-script] 코드 생성·검사 완료 · {len(encoded)}바이트")
    return {**script, 'url': '/api/jobs/' + job['id'] + '/blender-script'}
