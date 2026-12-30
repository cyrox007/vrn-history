"""Opt-in laboratory replay. No network, app imports, model installation or DB.
Inputs are explicitly supplied directories; hashes checked before inference.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import subprocess
import time
import unicodedata

HERE = Path(__file__).resolve().parent
MODEL_SHA = '659bfad16265836d472c98be7de7d6cb1ffedc9cacac8567b4e4063e3f1ff94a'

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def norm(s):
    return ' '.join(unicodedata.normalize('NFC', s).split())

def dehyph(s):
    return re.sub(r'([A-Za-zА-Яа-яЁёѢѣІіѲѳѴѵ])[-‐][ \t]*\r?\n\s*(?=[A-Za-zА-Яа-яЁёѢѣІіѲѳѴѵ])', r'\1', s)

def distance(a, b):
    if not a:
        return len(b)
    peq = {}
    for i, x in enumerate(a):
        peq[x] = peq.get(x, 0) | (1 << i)
    pv = (1 << len(a)) - 1
    mv = 0
    score = len(a)
    high = 1 << (len(a) - 1)
    mask = pv
    for y in b:
        eq = peq.get(y, 0)
        xv = eq | mv
        xh = ((((eq & pv) + pv) ^ pv) | eq)
        ph = mv | ~(xh | pv)
        mh = pv & xh
        score += bool(ph & high) - bool(mh & high)
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        pv = (mh | ~(xv | ph)) & mask
        mv = ph & xv
    return score

def score(a, b):
    a, b = norm(a), norm(b)
    return dict(chars=len(a), words=len(a.split()), char_edits=distance(a,b), word_edits=distance(a.split(),b.split()))

def aggregate(rows):
    summary = {}
    for c, psm in [('external-russian','default'), ('vev-provisional',3), ('vev-provisional',6)]:
        xx = [x for x in rows if x['corpus'] == c and x['psm'] == psm]
        if len(xx) != 5:
            raise ValueError(f'Expected five fixed inputs: {c} {psm}')
        ss = {}
        for typ in ['strict', 'dehyphenated']:
            q = {k:sum(x[typ][k] for x in xx) for k in ('chars','words','char_edits','word_edits')}
            q.update(CER=round(q['char_edits']/q['chars']*100,4), WER=round(q['word_edits']/q['words']*100,4))
            ss[typ] = q
        ss['seconds'] = sum(x['seconds'] for x in xx)
        summary[str((c,psm))] = ss
    return summary

def load(name):
    return json.loads((HERE/name).read_text(encoding='utf-8'))

def verify():
    # Compare bit-parallel distance to conventional DP on deterministic Unicode.
    def dp(a,b):
        prev=list(range(len(b)+1))
        for i,x in enumerate(a,1):
            cur=[i]
            for j,y in enumerate(b,1):
                cur.append(min(prev[j]+1,cur[j-1]+1,prev[j-1]+(x!=y)))
            prev=cur
        return prev[-1]
    rng=random.Random(123)
    for _ in range(500):
        a=[rng.choice('абвгѳѵ') for _ in range(rng.randrange(35))]
        b=[rng.choice('абвгѳѵ') for _ in range(rng.randrange(35))]
        assert distance(a,b)==dp(a,b)
    assert norm(' ѣ\nі ')=='ѣ і' and dehyph('сло-\nво')=='слово'
    assert dehyph('слово-слово')=='слово-слово'
    result=load('result-petr.json'); external=load('external-baseline.json'); vev=load('vev-baseline.json')
    manifest=load('vev-manifest.json'); sbb=load('sbb-manifest.json')
    assert result['model_sha256']==MODEL_SHA
    assert sha(HERE/'external-baseline.json')==result['baseline_external_sha256']
    assert sha(HERE/'vev-baseline.json')==result['baseline_vev_sha256']
    assert sha(HERE/'vev-manifest.json')==vev['manifest_sha256']
    assert [(x['scan'],x['status']) for x in sbb['page_statuses']]==[(5,'GT'),(6,'DONE'),(7,'DONE'),(8,'DONE'),(9,'DONE'),(10,'DONE')]
    assert len(sbb['pages'])==1 and sbb['pages'][0]['scan']==5
    expected=set()
    for r in external['rows']:
        expected.add(('external-russian',r['image'].split('/')[-1],'default',r['image_sha256'],r['reference_sha256']))
    for r in manifest['selection']:
        for psm in (3,6):
            expected.add(('vev-provisional',r['printed'],psm,r['image_sha256'],r['reference_sha256']))
    assert len(result['rows'])==15
    assert {(r['corpus'],r['page'],r['psm'],r['image_sha256'],r['reference_sha256']) for r in result['rows']}==expected
    assert aggregate(result['rows'])==result['summary']
    print('PASS: 500 metric crosschecks, fixed 15 inputs, aggregate and baseline SHA, six SBB statuses')
    return result, external, manifest

def replay(args):
    from PIL import Image
    reference, external, manifest=verify()
    model=args.tessdata/'ru-petr1708.traineddata'
    if sha(model)!=MODEL_SHA:
        raise ValueError('Model SHA mismatch')
    inputs=[]
    for r in external['rows']:
        inputs.append(('external-russian',r['image'].split('/')[-1],'default',args.external/r['image'].split('/')[-1],args.external/r['reference'].split('/')[-1],r['image_sha256'],r['reference_sha256']))
    for r in manifest['selection']:
        for psm in (3,6):
            inputs.append(('vev-provisional',r['printed'],psm,args.vev/r['image'],args.vev/r['reference'],r['image_sha256'],r['reference_sha256']))
    for _,_,_,p,q,ph,qh in inputs:
        if sha(p)!=ph or sha(q)!=qh:
            raise ValueError(f'Frozen input SHA mismatch: {p.name}')
        if p.stat().st_size>6*1024*1024:
            raise ValueError('Input size exceeds bound')
    rows=[]
    for corpus,page,psm,p,q,ph,qh in inputs:
        with Image.open(p) as im:
            if im.width*im.height>20_000_000:
                raise ValueError('Pixel bound exceeded')
            buf=io.BytesIO(); im.convert('L').save(buf,format='PNG')
        cmd=['tesseract','stdin','stdout','-l','ru-petr1708','--tessdata-dir',str(args.tessdata)]
        if psm!='default': cmd+=['--psm',str(psm)]
        t=time.monotonic()
        z=subprocess.run(cmd,input=buf.getvalue(),capture_output=True,env={**os.environ,'OMP_THREAD_LIMIT':'1','LC_ALL':'C'},timeout=60,check=True)
        if b'Failed loading language' in z.stderr or b'Error opening data file' in z.stderr:
            raise RuntimeError('Model load failed')
        text=z.stdout.decode('utf-8'); gt=q.read_text(encoding='utf-8-sig' if corpus=='external-russian' else 'utf-8')
        row=dict(corpus=corpus,page=page,psm=psm,image_sha256=ph,reference_sha256=qh,seconds=round(time.monotonic()-t,3),strict=score(gt,text),dehyphenated=score(dehyph(gt),dehyph(text)),ocr_sha256=hashlib.sha256(text.encode()).hexdigest())
        rows.append(row)
    # Only timing may differ. Never overwrite the frozen evidence.
    def key(r): return {k:v for k,v in r.items() if k!='seconds'}
    if [key(r) for r in rows]!=[key(r) for r in reference['rows']]:
        raise ValueError('Replay differs from recorded OCR/metrics; inspect tool/version differences')
    print('PASS: all 15 OCR output SHA and strict/dehyphenated scores reproduce; runtime excluded')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--verify',action='store_true',help='Only verify committed metadata and metric arithmetic; no inference')
    p.add_argument('--external',type=Path);p.add_argument('--vev',type=Path);p.add_argument('--tessdata',type=Path)
    a=p.parse_args()
    if a.verify: verify()
    elif all((a.external,a.vev,a.tessdata)): replay(a)
    else: p.error('supply --verify or all three explicit input paths')
