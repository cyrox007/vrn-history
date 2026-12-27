"""Bounded Greek–Latin printed OCR line pilot; no database or network access."""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import re
import subprocess
import unicodedata

CORPUS_REVISION = 'd2c4b09d12c2f73f804860938a7259317dca603c'
MODEL_REVISION = 'e12c65a915945e4c28e237a9b52bc4a8f39a0cec'
MODEL_BLOBS = {'grc': 'd556abf33b3347f0b7a50c55072fc59619f900aa', 'lat': '02b4059d9a5e53d110b072729183d63472d47ec9'}
BOOK = 'bsb10234118'
PAGES = ('0027', '0029', '0090', '0096', '0116', '0170')
TARGETS = {'0027_0': ['Ἀθάνα'], '0027_20': ['ΟΔΥΣΣΕΥΣ'], '0027_24': ['ΑΘΗΝΑ'], '0029_17': ['Ὀδυσσεῦ'], '0090_10': ['Sophocles','186'], '0096_5': ['1451'], '0096_21': ['Galenus'], '0096_27': ['Eustathius','788'], '0116_10': ['1384','Reiskius'], '0170_5': ['156'], '0170_21': ['Seidlerus','Bothius','Hermannus']}
LANGUAGES = ('grc','lat','grc+lat')

def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def blob_sha(p):
    b = p.read_bytes(); return hashlib.sha1(f'blob {len(b)}\0'.encode()+b).hexdigest()
def norm(s): return ' '.join(unicodedata.normalize('NFC', s).split())
def words(s): return set(re.findall(r"[^\W_]+(?:[’'][^\W_]+)*", s, flags=re.UNICODE))
def edit(a,b):
    row = list(range(len(b)+1))
    for i,x in enumerate(a,1):
        next_row=[i]
        for j,y in enumerate(b,1): next_row.append(min(row[j]+1,next_row[-1]+1,row[j-1]+int(x!=y)))
        row=next_row
    return row[-1]
def tag(s):
    names=[unicodedata.name(c,'') for c in s if c.isalpha()]
    greek=any('GREEK' in n for n in names); latin=any('LATIN' in n for n in names)
    return 'mixed' if greek and latin else 'greek' if greek else 'latin' if latin else 'other'
def make_manifest(corpus, tessdata):
    actual=subprocess.check_output(['git','-C',str(corpus),'rev-parse','HEAD'],text=True).strip()
    if actual!=CORPUS_REVISION: raise ValueError('corpus revision mismatch')
    base=Path('data')/BOOK; samples=[]; parent_images=[]; model_hashes={}
    for lang, expected in MODEL_BLOBS.items():
        p=tessdata/f'{lang}.traineddata'
        if blob_sha(p)!=expected: raise ValueError('model blob mismatch')
        model_hashes[lang]={'sha256':sha(p),'bytes':p.stat().st_size,'git_blob':expected}
    for page in PAGES:
        files=sorted((corpus/base/'GT-pairs').glob(f'{BOOK}_{page}_*.gt.txt'),key=lambda f:int(f.name.split('_')[-1].split('.')[0]))
        if len(files)<8: raise ValueError('missing selected page lines')
        parent=base/'imgs'/f'{BOOK}_{page}.png'; parent_images.append({'path':str(parent),'sha256':sha(corpus/parent)})
        for k in range(8):
            gt=files[k*(len(files)-1)//7]; image=gt.with_name(gt.name.removesuffix('.gt.txt')+'.png'); text=norm(gt.read_text(encoding='utf-8')); id=gt.name.removesuffix('.gt.txt').removeprefix(BOOK+'_'); targets=TARGETS.get(id,[])
            if not all(t in words(text) for t in targets): raise ValueError('semantic target missing in frozen GT')
            samples.append({'id':id,'page':page,'image':str(image.relative_to(corpus)),'image_sha256':sha(image),'gt':str(gt.relative_to(corpus)),'gt_sha256':sha(gt),'class':tag(text),'empty':not text,'targets_count':len(targets)})
    if len(samples)!=48 or len({s['id'] for s in samples})!=48: raise ValueError('sample coverage mismatch')
    return {'corpus_revision':CORPUS_REVISION,'model_revision':MODEL_REVISION,'corpus_license_sha256':sha(corpus/'LICENSE'),'model_license_sha256':sha(tessdata/'LICENSE'),'engine_version':subprocess.check_output(['tesseract','--version'],text=True).splitlines()[0],'model_hashes':model_hashes,'parent_images':parent_images,'samples':samples,'selection':'8 equally spaced indices per page of sorted complete GT-pair file list; empty GT excluded before inference','normalization':'NFC and collapsed whitespace only; case, punctuation, accents retained','targets_rule':'16 exact tokens, fixed names and numeric references in known GT; not proof of historical entities'}
def run(corpus,tessdata,manifest):
    if manifest!=make_manifest(corpus,tessdata): raise ValueError('frozen manifest mismatch')
    output={}
    for lang in LANGUAGES:
        stats=collections.defaultdict(collections.Counter)
        for s in manifest['samples']:
            if s['empty']: continue
            gt=norm((corpus/s['gt']).read_text(encoding='utf-8'))
            result=subprocess.run(['tesseract',str(corpus/s['image']),'stdout','--tessdata-dir',str(tessdata),'-l',lang,'--oem','1','--psm','7'],capture_output=True,check=True,text=True,timeout=30)
            pred=norm(result.stdout); targets=TARGETS.get(s['id'],[])
            row={'lines':1,'characters':len(gt),'character_errors':edit(gt,pred),'words':len(gt.split()),'word_errors':edit(gt.split(),pred.split()),'targets':len(targets),'targets_correct':sum(t in words(pred) for t in targets)}
            for key in ('all',s['class'],'page:'+s['page']): stats[key].update(row)
        output[lang]={k:dict(v) for k,v in sorted(stats.items())}
    return {'manifest':manifest,'metrics':output,'method':'Tesseract LSTM OEM1 PSM7, exact unprocessed line crops; grc/lat/grc+lat; all variants predefined; no selection by OCR result'}
def write(path,value):
    with path.open('x',encoding='utf8') as f: json.dump(value,f,ensure_ascii=False,indent=2,sort_keys=True); f.write('\n')
def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('mode',choices=('freeze','run')); p.add_argument('--corpus',type=Path,required=True); p.add_argument('--tessdata',type=Path,required=True); p.add_argument('--manifest',type=Path,required=True); p.add_argument('--output',type=Path); a=p.parse_args()
    if a.mode=='freeze': write(a.manifest,make_manifest(a.corpus,a.tessdata))
    else:
        if not a.output: p.error('--output required')
        write(a.output,run(a.corpus,a.tessdata,json.loads(a.manifest.read_text())))
if __name__=='__main__': main()
