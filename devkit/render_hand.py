"""Render a rigged hand with a known pose. Needs "pip install bpy" (Python 3.13).
use: python render_hand.py data/one.json outdir"""
from pathlib import Path
HERE = Path(__file__).resolve().parent
APP = HERE.parent / "hand-cad-companion"

import bpy,sys,json,math,os
from mathutils import Matrix,Vector,Euler,Quaternion
J=json.load(open(sys.argv[1]));out=sys.argv[2];os.makedirs(out,exist_ok=True)
bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete()
FING=['thumb','index-finger','middle-finger','ring-finger','pinky-finger']
def skin(name,c):
    m=bpy.data.materials.new(name);m.use_nodes=True;b=next(n for n in m.node_tree.nodes if n.type=='BSDF_PRINCIPLED')
    b.inputs['Base Color'].default_value=(*c,1);b.inputs['Roughness'].default_value=.55
    try: b.inputs['Subsurface Weight'].default_value=.15;b.inputs['Subsurface Radius'].default_value=(.01,.004,.002)
    except KeyError: pass
    return m
sk=skin('skin',(.62,.36,.25));sl=skin('sleeve',(.10,.13,.2))
class Hand:
    def __init__(s,side):
        before=set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=f'{HERE}/data/hand_model/{side}.glb')
        new=[o for o in bpy.data.objects if o not in before]
        s.arm=next(o for o in new if o.type=='ARMATURE')
        for o in new:
            if o.type=='MESH':
                if 'Ico' in o.name: bpy.data.objects.remove(o);continue
                o.data.materials.clear();o.data.materials.append(sk)
                for p in o.data.polygons:p.use_smooth=True
                sd=o.modifiers.new('s','SUBSURF');sd.render_levels=1
        s.arm.matrix_world=Matrix()
        s.rest={b.name:b.matrix_local.copy() for b in s.arm.data.bones}
        s.wrist=s.rest['wrist'].translation.copy();s.side=side
        bpy.ops.mesh.primitive_cylinder_add(radius=.031,depth=.26,vertices=32);s.fore=bpy.context.object;s.fore.data.materials.append(sl)
        # canonical frame: x = across (towards index), y = fingers up, z = palm normal (out of palm)
        k=s.rest['middle-finger-phalanx-proximal'].translation
        y=(k-s.wrist).normalized();x=(s.rest['index-finger-phalanx-proximal'].translation-s.rest['pinky-finger-phalanx-proximal'].translation);x=(x-y*x.dot(y)).normalized();z=x.cross(y)
        tip=s.rest['thumb-tip'].translation-s.wrist
        if side=='left':pass
        s.palm=(s.rest['middle-finger-phalanx-proximal'].translation+s.wrist)/2
        s.C=Matrix((x,y,z))   # rows: world->canon
        s.n=z
    def pose(s,curl,R,t):
        """curl: per finger list of 3 flexion angles (deg); R canonical->camera; t palm centre"""
        G=Matrix.Translation(t)@R.to_4x4()@s.C.to_4x4()@Matrix.Translation(-s.palm)
        mats={'wrist':s.rest['wrist'].copy()}
        for f,ang in zip(FING,curl):
            names=[n for n in s.rest if n.startswith(f)]
            acc=Matrix();
            order=['metacarpal','phalanx-proximal','phalanx-intermediate','phalanx-distal','tip']
            names=[f'{f}-{o}' for o in order if f'{f}-{o}' in s.rest]
            joints=names[1:-1] if f!='thumb' else names[:-1]
            k=0
            for n in names:
                r=s.rest[n]
                if n in joints and k<len(ang):
                    p=r.translation;ax=r.to_3x3().col[0]
                    a=ang[k];k+=1
                    rot=Quaternion(ax,math.radians(-a)).to_matrix().to_4x4()
                    if f=='thumb' and k==1: rot=Quaternion(r.to_3x3().col[1],math.radians(ang[3] if len(ang)>3 else 0)).to_matrix().to_4x4()@rot
                    acc=acc@Matrix.Translation(p)@rot@Matrix.Translation(-p)
                mats[n]=acc@r
        for pb in s.arm.pose.bones:
            pb.matrix=G@mats[pb.name]
            bpy.context.view_layer.update()
        d=(s.wrist-s.rest['middle-finger-phalanx-proximal'].translation).normalized()
        c=s.wrist+d*.125;q=Vector((0,0,1)).rotation_difference(d)
        s.fore.matrix_world=G@Matrix.Translation(c)@q.to_matrix().to_4x4()@Matrix.Diagonal((.62 if abs(s.n.x)>.7 else 1,1 if abs(s.n.x)>.7 else .62,1,1))
sc=bpy.context.scene;sc.render.engine='CYCLES';sc.cycles.samples=J.get('samples',10);sc.cycles.use_denoising=True;sc.cycles.max_bounces=3
sc.render.resolution_x,sc.render.resolution_y=640,480;sc.render.image_settings.file_format='JPEG';sc.render.image_settings.quality=92
sc.view_settings.view_transform='Standard'
cam=bpy.data.objects.new('c',bpy.data.cameras.new('c'));sc.collection.objects.link(cam);sc.camera=cam;cam.data.angle=math.radians(J.get('hfov',65));cam.data.clip_start=.01
# camera at the origin looks along -Z(blender camera). Hand is at z<0.
def light(p,e,s):
    l=bpy.data.lights.new('l','AREA');l.energy=e;l.size=s;o=bpy.data.objects.new('l',l);sc.collection.objects.link(o);o.location=p;o.rotation_euler=(Vector((0,0,-.55))-Vector(p)).to_track_quat('-Z','Y').to_euler()
light((-.5,.7,.1),9,.5);light((.7,.1,.2),4,.6)
bpy.ops.mesh.primitive_plane_add(size=6,location=(0,0,-1.6));bpy.context.object.data.materials.append(skin('wall',tuple(J.get('wall',(.42,.44,.46)))))
w=bpy.data.worlds.new('w');sc.world=w;w.use_nodes=True;w.node_tree.nodes['Background'].inputs[0].default_value=(.8,.85,1,1);w.node_tree.nodes['Background'].inputs[1].default_value=.35
H={}
if any(len(f)>0 for f in J['frames']):
    for h in J['frames'][0]: H[h['side']]=Hand(h['side'])
for i,f in enumerate(J['frames']):
    for h in f:
        R=Matrix(h['R']);H[h['side']].pose(h['curl'],R,Vector(h['t']))
    sc.render.filepath=f'{out}/{i:04d}.jpg';bpy.ops.render.render(write_still=True)
