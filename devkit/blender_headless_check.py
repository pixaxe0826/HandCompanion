"""Add-on check without a window. use: python blender_headless_check.py (pip install bpy==5.2.6, Python 3.13)"""
import tempfile,os
from pathlib import Path
HERE = Path(__file__).resolve().parent
APP = HERE.parent / "hand-cad-companion"
import bpy,sys,json,socket,time,math,random,subprocess
from mathutils import Vector,Quaternion
Z=str(APP/'hand_companion_blender.zip')
X=os.path.join(tempfile.gettempdir(),'hcc_test.blend').replace(os.sep,'/')
print(bpy.app.version_string,bpy.ops.extensions.package_install_files(filepath=Z,repo='user_default',enable_on_install=True))
name=[k for k in bpy.context.preferences.addons.keys() if 'hand' in k][0];m=sys.modules[name];m._server.stop();m._server=m.Server(47999);m._server.start()
bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete();prev=None
for i in range(6):
    bpy.ops.mesh.primitive_cube_add(size=1,location=(3,1,i*1.0));o=bpy.context.object;o.name='P%d'%i
    if i%3==1:
        prev.rotation_euler=(.3,.2,.9);prev.scale=(1.5,.7,1.1);bpy.context.view_layer.update();o.parent=prev;o.matrix_parent_inverse=prev.matrix_world.inverted()
    prev=o
bpy.ops.object.select_all(action='DESELECT');up=bpy.context.view_layer.update;up()
W=lambda:{o.name:[tuple(r) for r in o.matrix_world] for o in bpy.data.objects}
dev=lambda a,b:max(abs(x-y) for k in a for r,s in zip(a[k],b[k]) for x,y in zip(r,s))
w0=W();s=socket.create_connection(('127.0.0.1',47999));time.sleep(.7)
def go(n=60,**k):
    s.sendall(json.dumps(k).encode()+b'\n');time.sleep(.05)
    for _ in range(n): m.tick()
    up();return json.loads(s.recv(99999).splitlines()[-1])
v=m.find_view();r3=v[3];print('region',v[2].width,v[2].height,'winmat',r3.window_matrix[1][1])
r3.view_location=(3,1,2.5);None
# 1 the pivot (model centre) must keep its place in the view while the model turns and grows
V=lambda p:(r3.view_rotation.inverted()@(Vector(p)-r3.view_location),r3.view_distance)
r3.view_location=(2,2,1);go(hold=True);c=m._pivot.copy();print('pivot',tuple(round(x,3) for x in c))
a,da=V(c);q0=r3.view_rotation.copy()
T=Quaternion((.3,.5,.8),1.1);go(turn=list(T),zoom=1.8)
b,db=V(c);print('pivot view shift/dist before',tuple(round(x/da,4) for x in a),'after',tuple(round(x/db,4) for x in b),'zoom',round(da/db,4))
rel=r3.view_rotation.inverted()@q0;print('turn error deg',round(math.degrees(rel.rotation_difference(T).angle),4))
# point on the front must move right for +y turn
# 2 pan
r3.window_matrix;b0,_=V(c);go(pan_x=.1);b1,_=V(c);print('pan moved model right by view heights',round((b1.x-b0.x)/m.view_height(r3),3))
r3.view_rotation=Quaternion((1,0,0),math.pi/2)
for t in ('P4','P1'):
    m._part=t;p=bpy.data.objects[t].matrix_world.translation.copy();r=go(part=[.2,.1,0]);d=bpy.data.objects[t].matrix_world.translation-p;h=m.view_height(r3,p);print(t,'moved / view height',[round(x/h,3) for x in d],r['parts'],go(drop=True)['part']=='')
w1=W();print('others still',max(abs(w1[k][i][3]-w0[k][i][3]) for k in ('P0','P3','P5') for i in range(3)))
# 4 explode with pulled parts, save, restore
go(explode=.8,axis='auto');w2=W();bpy.ops.wm.save_as_mainfile(filepath=X);up();print('exploded kept after save',dev(W(),w2))
print('saved file ok',subprocess.run([sys.executable,'-c',"import bpy;bpy.ops.wm.open_mainfile(filepath='"+X+"');print([[round(v,4) for v in bpy.data.objects['P%d'%i].matrix_world.translation] for i in range(6)], sum('hcc_base' in o for o in bpy.data.objects))"],capture_output=True,text=True).stdout.strip().splitlines()[-1]==str([[round(w0['P%d'%i][k][3],4) for k in range(3)] for i in range(6)])+' 0')
print(go(explode=-.9),'assembled',dev(W(),w0))
m._part='P2';go(part=[.3,0,0]);print('clap',go(collapse=True)['parts'],dev(W(),w0));print(go(home=True))
