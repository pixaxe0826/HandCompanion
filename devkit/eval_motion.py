"""Compare the followed motion with the known hand motion.
use: python eval_motion.py one|two [v] [wide]
wide: cut each picture to 16:9, as many webcams do. The width and the lens stay the same, so only
the pan (unit = picture height) changes: it becomes 4/3 times as large."""
from pathlib import Path
HERE = Path(__file__).resolve().parent
APP = HERE.parent / "hand-cad-companion"
import sys,json,cv2,numpy as np,math;sys.path.insert(0,str(APP))
from companion import rot
from companion.config import Config
from companion.gestures import *
from companion.hands import HandDetector
name=sys.argv[1];FPS=15;G=json.load(open(f'{HERE}/data/{name}_gt.json'));d=HandDetector();e=GestureEngine(Config());acc={};order=[];log=[];shape=[]
tot=Command()
for i,g in enumerate(G):
    im=cv2.imread(f'{HERE}/data/{name}/{i:04d}.jpg')
    if im is None: break
    if 'wide' in sys.argv: im=im[60:420]
    H,W=im.shape[:2]
    rgb=cv2.cvtColor(cv2.flip(im,1),cv2.COLOR_BGR2RGB).copy();t=i/FPS
    hs=[e.observe(a,b,W,H) for a,b in d.detect(rgb,t)];c=e.update(hs,t)
    if g['tag'] not in acc: acc[g['tag']]=Command();order.append(g['tag'])
    acc[g['tag']].merge(c);tot.merge(c)
    log.append((i,g['tag'],e.mode,[h.shape for h in hs],[round(h.bend) for h in hs]))
    ks=[(k.shape,round(math.degrees(rot.angle(k.turn.q))),k.bad) for k in e.tracks]
    if 'v' in sys.argv[2:]: print(i,g['tag'],g.get('r',''),e.mode,log[-1][3:],ks,'%.2f'%(hs[0].depth if hs else 0),[round(math.degrees(v),1) for v in rot.to_rotvec(c.turn)])
    for f in('pick','fit','home','focus','collapse','drop'):
        if getattr(c,f): print('   EVENT',i,f)
last=None
for l in log:
    k=(l[2],tuple(l[3]))
    if k!=last: print(*l);last=k
print('%-9s %28s  pan            zoom  explode'%('segment','turn x y z (deg)'))
for k in order:
    c=acc[k];print('%-9s %28s  %+.2f %+.2f   %.2f  %.2f'%(k,np.round(np.degrees(rot.to_rotvec(c.turn)),1),c.pan_x,c.pan_y,c.zoom,c.explode))
