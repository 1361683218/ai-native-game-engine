"""把 Radiance .hdr（RGBE）转成引擎可加载的 tonemapped PNG。

引擎的 image crate 不解码 HDR；这里做 RGBE 解码 + Reinhard tonemap + gamma。
用法：python3 tools/hdr2png.py <in.hdr> <out.png> [exposure]
"""
import math,sys
from pathlib import Path
from PIL import Image
src=Path(sys.argv[1]); out=Path(sys.argv[2])
data=src.read_bytes(); pos=0
while True:
    end=data.index(b'\n',pos); line=data[pos:end]; pos=end+1
    if line.startswith(b'-Y '):
        parts=line.split(); h=int(parts[1]); w=int(parts[3]); break
rows=[]
for y in range(h):
    hdr=data[pos:pos+4]; pos+=4
    assert hdr[0]==2 and hdr[1]==2 and ((hdr[2]<<8)|hdr[3])==w
    row=[[0,0,0,0] for _ in range(w)]
    for c in range(4):
        x=0
        while x<w:
            b=data[pos]; pos+=1
            if b>128:
                cnt=b-128; val=data[pos]; pos+=1
                for k in range(cnt): row[x+k][c]=val
                x+=cnt
            else:
                cnt=b
                for k in range(cnt):
                    row[x+k][c]=data[pos]; pos+=1
                x+=cnt
    rows.append(row)
img=Image.new('RGB',(w,h)); px=img.load()
exp=float(sys.argv[3]) if len(sys.argv)>3 else 1.0
for y,row in enumerate(rows):
    for x,(r,g,b,e) in enumerate(row):
        if e==0: rgb=(0,0,0)
        else:
            scale=math.ldexp(exp,e-136)
            tm=[v/(1+v) for v in (r*scale,g*scale,b*scale)]
            rgb=tuple(min(255,int((v**(1/2.2))*255)) for v in tm)
        px[x,y]=rgb
img.save(out)
print('saved',out,img.size,'top',img.getpixel((512,20)),'center',img.getpixel((512,256)))
