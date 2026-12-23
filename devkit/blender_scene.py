"""Test assembly plus a log of the view. use: blender --python blender_scene.py"""
from pathlib import Path
HERE = Path(__file__).resolve().parent
APP = HERE.parent / "hand-cad-companion"
import bpy,math,json,time
from mathutils import Vector
bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete()
def mat(n,c):
    m=bpy.data.materials.new(n);m.diffuse_color=(*c,1);return m
def cyl(n,r,d,z,c,x=0,y=0,v=48):
    bpy.ops.mesh.primitive_cylinder_add(radius=r,depth=d,location=(x,y,z),vertices=v);o=bpy.context.object;o.name=n;o.data.materials.append(mat(n,c));return o
cyl('Base',2,.5,0,(.2,.3,.4));cyl('Bearing',1.1,.35,.45,(.75,.75,.78));cyl('Housing',1.6,.9,1.1,(.15,.45,.7));cyl('Shaft',.35,3.6,1.2,(.8,.8,.82));cyl('Cap',1.7,.25,1.7,(.85,.4,.15))
for i in range(6):
    a=i*math.pi/3;cyl('Bolt%d'%i,.12,.6,1.95,(.1,.1,.1),1.4*math.cos(a),1.4*math.sin(a),6)
bpy.data.objects['Bearing'].parent=bpy.data.objects['Base']
bpy.data.objects['Bearing'].matrix_parent_inverse=bpy.data.objects['Base'].matrix_world.inverted()
bpy.ops.object.select_all(action='DESELECT')
orig={o.name:tuple(o.location) for o in bpy.data.objects}
import addon_utils
try: bpy.ops.preferences.addon_install(filepath=str(APP/'hand_companion_blender.zip'))
except Exception as e: print('INSTALL',e)
print('ENABLE',addon_utils.enable('hand_companion'))
t0=time.time();log=open(str(HERE/'view_log.jsonl'),'w')
def rec():
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type=='VIEW_3D':
                r=a.spaces.active.region_3d;a.spaces.active.shading.color_type='MATERIAL'
                e=r.view_rotation.to_euler()
                log.write(json.dumps(dict(t=time.time(),yaw=math.degrees(e.z),pitch=math.degrees(e.x),roll=math.degrees(e.y),part=__import__('sys').modules['hand_companion']._part,dist=r.view_distance,cap=bpy.data.objects['Cap'].matrix_world.translation.z,bearing=bpy.data.objects['Bearing'].matrix_world.translation.z,moved=max((Vector(orig[n])-bpy.data.objects[n].location).length for n in orig),props=sum('hcc_base' in o for o in bpy.data.objects)))+'\n');log.flush()
    return .1
bpy.app.timers.register(rec,first_interval=1)
