"""Bounded full-page OCR/layout experiment on exact licensed historical inputs.
No network, database, product runtime or writing to source files.
"""
import argparse
import collections
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess
import unicodedata
import numpy as np
from PIL import Image, __version__ as pillow_version

CORPUS_REV='d2c4b09d12c2f73f804860938a7259317dca603c'
MODEL_REV='e12c65a915945e4c28e237a9b52bc4a8f39a0cec'
MODELS={'grc':'d556abf33b3347f0b7a50c55072fc59619f900aa','lat':'02b4059d9a5e53d110b072729183d63472d47ec9','eng':'176dc3220de7db34d3b3aecbfa42043a6038348b'}
# Reference order specified *before OCR*, by visual reading of the published pages.
# Parent GT provides text and geometry, not an independently reviewed reading order.
PAGES=(('bsb10234118','0501','grc+lat',list(range(39))),('bsb10234118','0091','grc+lat',list(range(39))),('cu31924087948174','0051','grc+eng',[0,1,2,3,4,5,45,6,7,8,9,10,46,11,12,13,14,15,16,47,17]+list(range(18,45))+list(range(48,74))))
PARAMS={'ink_threshold':180,'horizontal_low_ink_ratio':0.003,'horizontal_min_gap_page_ratio':0.018,'vertical_low_ink_ratio':0.01,'vertical_min_gap_page_ratio':0.018,'vertical_central_range':[0.25,0.75],'vertical_min_band_height_page_ratio':0.12,'vertical_min_ink_each':0.20,'vertical_min_shared_row_support':0.50,'iou_match':0.50,'split_gt_coverage_each':0.20,'merge_gt_coverage_each':0.50}

def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def blob_sha(p):
    b=p.read_bytes();return hashlib.sha1(f'blob {len(b)}\0'.encode()+b).hexdigest()
def norm(value):return ' '.join(unicodedata.normalize('NFC',value).split())
def distance(a,b):
    if len(a)<len(b):a,b=b,a
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        new=[i]
        for j,y in enumerate(b,1):new.append(min(row[j]+1,new[-1]+1,row[j-1]+int(x!=y)))
        row=new
    return row[-1]
def area(b):return max(0,b[2]-b[0])*max(0,b[3]-b[1])
def intersection(a,b):return max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
def iou(a,b):
    n=intersection(a,b); d=area(a)+area(b)-n; return n/d if d else 0

def runs(arr):
    start=None
    for i,v in enumerate(arr):
        if bool(v) and start is None:start=i
        elif not bool(v) and start is not None:yield start,i;start=None
    if start is not None:yield start,len(arr)

def split_layout(img):
    """Image-only geometry. Partition every page pixel (no GT, no data-specific crop)."""
    gray=np.asarray(img.convert('L'));h,w=gray.shape;ink=gray<PARAMS['ink_threshold']
    rows=ink.sum(axis=1)>max(2,w*PARAMS['horizontal_low_ink_ratio'])
    active=np.flatnonzero(rows)
    if not len(active):return [(0,0,w,h)]
    cuts=[0]+[(a+b)//2 for a,b in runs(~rows) if 0<a and b<h and a>active[0] and b<=active[-1] and b-a>=max(16,h*PARAMS['horizontal_min_gap_page_ratio'])]+[h]
    result=[]
    for top,bottom in zip(cuts,cuts[1:]):
        band=ink[top:bottom];bh=bottom-top
        if bh<h*PARAMS['vertical_min_band_height_page_ratio'] or not band.any(): result.append((0,top,w,bottom));continue
        options=[]
        for a,b in runs(band.sum(axis=0)<=max(1,bh*PARAMS['vertical_low_ink_ratio'])):
            middle=(a+b)//2
            if not (w*.25<=middle<=w*.75 and b-a>=max(12,w*PARAMS['vertical_min_gap_page_ratio'])):continue
            left=band[:,:middle]; right=band[:,middle:]; total=int(band.sum())
            if min(int(left.sum()),int(right.sum()))<total*PARAMS['vertical_min_ink_each']:continue
            lrows=left.sum(axis=1)>max(2,middle*PARAMS['horizontal_low_ink_ratio']);rrows=right.sum(axis=1)>max(2,(w-middle)*PARAMS['horizontal_low_ink_ratio'])
            if int((lrows&rrows).sum())<PARAMS['vertical_min_shared_row_support']*int((lrows|rrows).sum()):continue
            options.append((b-a,-abs(middle-w/2),middle))
        if options:
            middle=max(options)[2];result.extend([(0,top,middle,bottom),(middle,top,w,bottom)])
        else:result.append((0,top,w,bottom))
    if sum(area(b) for b in result)!=w*h:raise AssertionError('partition lost pixels')
    return result

def reference(corpus,book,page,order):
    base=corpus/'data'/book; name=f'{book}_{page}.png'; tsv=base/f'{book}_training.tsv'; olr=base/f'{book}_olr.tsv'; path=base/'imgs'/name
    with Image.open(path) as img:w,h=img.size
    rows=[]
    for line in tsv.read_text(encoding='utf-8').splitlines():
        if not line.startswith(name+'\t'):continue
        _,bbox,text=line.split('\t',2);box=tuple(map(int,bbox.split()));text=norm(text)
        if len(box)!=4 or not area(box) or not text or not (0<=box[0]<box[2]<=w and 0<=box[1]<box[3]<=h):raise ValueError('invalid annotated row')
        rows.append((box,text))
    if sorted(order)!=list(range(len(rows))):raise ValueError('incomplete reference order')
    return path,[rows[i] for i in order],{'image':str(path.relative_to(corpus)),'image_sha256':sha(path),'width':w,'height':h,'text_boxes_sha256':sha(tsv),'region_annotations_sha256':sha(olr),'annotated_rows':len(rows),'reference_order':order}

def manifest(corpus,tessdata):
    if subprocess.check_output(['git','-C',str(corpus),'rev-parse','HEAD'],text=True).strip()!=CORPUS_REV or subprocess.check_output(['git','-C',str(corpus),'status','--porcelain','--untracked-files=no'],text=True).strip():raise ValueError('corpus changed')
    weights={}
    for lang,b in MODELS.items():
        p=tessdata/f'{lang}.traineddata'
        if blob_sha(p)!=b:raise ValueError('wrong official weight')
        weights[lang]={'sha256':sha(p),'bytes':p.stat().st_size,'git_blob':b}
    pages=[]
    for book,page,lang,order in PAGES:
        path,rows,receipt=reference(corpus,book,page,order); paired=collections.Counter(norm(f.read_text(encoding='utf-8')) for f in (path.parent.parent/'GT-pairs').glob(f'{book}_{page}_*.gt.txt')); coordinate=collections.Counter(t for _,t in rows); pages.append(receipt|{'paired_rows':sum(paired.values()),'paired_exact_text_matches':sum((paired&coordinate).values()),'paired_empty_rows':paired[''],'book':book,'page':page,'languages':lang,'reference_characters':len(norm(' '.join(t for _,t in rows))),'reference_words':len(norm(' '.join(t for _,t in rows)).split())})
    return {'corpus_revision':CORPUS_REV,'model_revision':MODEL_REV,'source_license_sha256':sha(corpus/'LICENSE'),'model_license_sha256':sha(tessdata/'LICENSE'),'weights':weights,'tesseract':subprocess.check_output(['tesseract','--version'],text=True).splitlines()[0],'numpy':np.__version__,'pillow':pillow_version,'script_sha256':sha(Path(__file__)),'parameters':PARAMS,'pages':pages,'reference_order_note':'visual reading order frozen before OCR; corpus provides independent GT text and boxes; reading order by single reviewer'}

def ocr(image,tessdata,lang,psm,offset):
    # PNG encodes unchanged region pixels; no file with source or recognized text is saved.
    buffer=io.BytesIO(); image.save(buffer,format='PNG'); proc=subprocess.run(['tesseract','stdin','stdout','--tessdata-dir',str(tessdata),'-l',lang,'--oem','1','--psm',str(psm),'-c','tessedit_create_tsv=1'],input=buffer.getvalue(),capture_output=True,check=True,timeout=120)
    if not proc.stdout.startswith(b'level\t'):raise ValueError('Tesseract TSV unavailable')
    groups={};ox,oy=offset
    for r in csv.DictReader(io.StringIO(proc.stdout.decode('utf-8')),delimiter='\t',quoting=csv.QUOTE_NONE):
        if r['level']!='5' or not r['text'].strip():continue
        key=tuple(r[k] for k in ('page_num','block_num','par_num','line_num'));x=int(r['left'])+ox;y=int(r['top'])+oy;b=(x,y,x+int(r['width']),y+int(r['height'])); groups.setdefault(key,[]).append((b,r['text']))
    return [((min(b[0] for b,_ in items),min(b[1] for b,_ in items),max(b[2] for b,_ in items),max(b[3] for b,_ in items)),norm(' '.join(t for _,t in items))) for items in groups.values()]

def score(gt,pred):
    target=norm(' '.join(t for _,t in gt));actual=norm(' '.join(t for _,t in pred)); matches=[];seen_g=set();seen_p=set()
    pairs=sorted(((-iou(g,p),i,j) for i,(g,_) in enumerate(gt) for j,(p,_) in enumerate(pred) if iou(g,p)>=PARAMS['iou_match']))
    for _,i,j in pairs:
        if i not in seen_g and j not in seen_p:matches.append((i,j));seen_g.add(i);seen_p.add(j)
    ordered=sorted(matches);inv=sum(a[1]>b[1] for k,a in enumerate(ordered) for b in ordered[k+1:]);pair_count=len(ordered)*(len(ordered)-1)//2
    split=sum(sum(intersection(g,p)/area(g)>=PARAMS['split_gt_coverage_each'] and intersection(g,p)/area(p)>=.5 for p,_ in pred)>=2 for g,_ in gt)
    merge=sum(sum(intersection(g,p)/area(g)>=PARAMS['merge_gt_coverage_each'] for g,_ in gt)>=2 for p,_ in pred)
    return {'reference_rows':len(gt),'recognized_rows':len(pred),'geometry_matches':len(matches),'unmatched_gt_rows':len(gt)-len(matches),'unmatched_ocr_rows':len(pred)-len(matches),'possible_split_gt_rows':split,'possible_merged_ocr_rows':merge,'reading_order_inversions':inv,'reading_order_pairs':pair_count,'characters':len(target),'character_errors':distance(target,actual),'words':len(target.split()),'word_errors':distance(target.split(),actual.split()),'matched_characters':sum(len(gt[i][1]) for i,j in matches),'matched_character_errors':sum(distance(gt[i][1],pred[j][1]) for i,j in matches),'matched_words':sum(len(gt[i][1].split()) for i,j in matches),'matched_word_errors':sum(distance(gt[i][1].split(),pred[j][1].split()) for i,j in matches)}

def run(corpus,tessdata,frozen):
    if manifest(corpus,tessdata)!=frozen:raise ValueError('frozen manifest mismatch')
    cases=[]
    for book,page,lang,order in PAGES:
        path,gt,_=reference(corpus,book,page,order)
        with Image.open(path) as source:
            image=source.convert('L');base=ocr(image,tessdata,lang,3,(0,0));blocks=split_layout(image);split=[]
            for b in blocks:split.extend(ocr(image.crop(b),tessdata,lang,6,b[:2]))
        cases.append({'book':book,'page':page,'languages':lang,'automatic_blocks':[list(b) for b in blocks],'baseline_psm3':score(gt,base),'projection_psm6':score(gt,split)})
    return {'manifest':frozen,'cases':cases,'note':'No GT passed to image segmentation; matched-only metrics exclude missed rows and are descriptive, not end-to-end accuracy.'}

def write(path,data):
    with path.open('x',encoding='utf8') as f:json.dump(data,f,ensure_ascii=False,indent=2,sort_keys=True);f.write('\n')
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('mode',choices=('freeze','run'));p.add_argument('--corpus',required=True,type=Path);p.add_argument('--tessdata',required=True,type=Path);p.add_argument('--manifest',required=True,type=Path);p.add_argument('--output',type=Path);a=p.parse_args()
    if a.mode=='freeze':write(a.manifest,manifest(a.corpus,a.tessdata))
    else:
        if not a.output:p.error('--output required')
        write(a.output,run(a.corpus,a.tessdata,json.loads(a.manifest.read_text())))
if __name__=='__main__':main()
