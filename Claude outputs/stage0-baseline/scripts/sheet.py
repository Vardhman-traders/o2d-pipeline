import sys,glob,os
import fitz
src='D:/o2d-pipeline/Claude outputs/stage0-baseline/screens/'
def sheet(files,out,cols,w,hmax):
    n=len(files);rows=-(-n//cols);d=fitz.open();p=d.new_page(width=cols*(w+8),height=rows*(hmax+22))
    for i,f in enumerate(files):
        x=(i%cols)*(w+8);y=(i//cols)*(hmax+22);im=fitz.Pixmap(f);h=im.height*w/im.width
        p.insert_text((x+2,y+12),os.path.basename(f)[:-4][:48],fontsize=10)
        if h>hmax:
            t=fitz.Pixmap(im,0) if im.alpha else im; r=fitz.IRect(0,0,im.width,int(im.width*hmax/w)); c=fitz.Pixmap(t.colorspace,r); c.copy(t,r); im=c;h=hmax
        p.insert_image(fitz.Rect(x,y+16,x+w,y+16+h),pixmap=im)
    p.get_pixmap(dpi=72).save(out)
for name,keys in (('x',('xportal','xorders','xmods','xatt')),):
    fs=[f for k in keys for f in sorted(glob.glob(src+k+'__*_1440.png'))]
    sheet(fs,f'sheet_{name}.png',6,330,260)
