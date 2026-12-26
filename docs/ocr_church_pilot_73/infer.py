"""Private, reproducible pilot only; no external model code, provider, or site runtime."""
from pathlib import Path
import hashlib,json,zipfile,unicodedata,time,sys
import numpy as np
from PIL import Image
import onnxruntime as ort
root=Path(__file__).parent
manifest=root/"preregistered-gt.json"
def sha(b):return hashlib.sha256(b).hexdigest()
assert sha(manifest.read_bytes())=="130ecddfbd677a9953312d6de588a329d29a4def37e53ef3380f27a58fa7c138"
m=json.loads(manifest.read_text())
pack=root/"cu_synodal.typolith-pack"
assert sha(pack.read_bytes())==m["model"]["pack_sha256"]
with zipfile.ZipFile(pack) as z:
 pm=json.loads(z.read("pack.json"))
 files={x["path"]:x for x in pm["files"]}
 def member(name):
  d=z.read(name);assert len(d)==files[name]["bytes"] and sha(d)==files[name]["sha256"],name
  return d
 meta=json.loads(member("models/cu_synodal.typolith-model.json"))
 models={key:member(name) for key,name in [("fp32","models/cu_synodal.onnx"),("int8","models/cu_synodal.int8.onnx")]}
assert (meta["channels"],meta["input_height"],meta["input_layout"],meta["pad_mode"],meta["invert"],meta["blank_index"])==(3,64,"NCHW","edge_bg",False,0)
def norm(t):return " ".join(unicodedata.normalize("NFC",t).split())
def letters(t):return "".join(c for c in unicodedata.normalize("NFD",t) if not unicodedata.category(c).startswith("M"))
def distance(a,b):
 prev=list(range(len(b)+1))
 for i,x in enumerate(a,1):
  row=[i]
  for j,y in enumerate(b,1):row.append(min(prev[j]+1,row[-1]+1,prev[j-1]+(x!=y)))
  prev=row
 return prev[-1]
def errors(ref,hyp):
 a,b=norm(ref),norm(hyp); aw,bw=a.split(),b.split(); al,bl=letters(a),letters(b)
 return {"chars":len(a),"char_errors":distance(a,b),"words":len(aw),"word_errors":distance(aw,bw),"no_combining_chars":len(al),"no_combining_errors":distance(al,bl)}
def add_metrics(xs):
 return {k:sum(x[k] for x in xs) for k in ("chars","char_errors","words","word_errors","no_combining_chars","no_combining_errors")}
def tensor(crop):
 w,h=crop.size; target_h=meta["input_height"];target_w=max(8,min(meta["max_width"],round(w*target_h/h)))
 arr=np.asarray(crop.convert("RGB").resize((target_w,target_h),Image.Resampling.BILINEAR),np.float32)/255
 arr=(arr-meta["mean"])/meta["std"]
 xpad=meta["pad_x"];right=(-(target_w+2*xpad))%meta["width_multiple"]
 bg=np.percentile(arr.reshape(-1,3),80,axis=0).astype(np.float32)
 padded=np.empty((target_h,target_w+2*xpad+right,3),np.float32);padded[:]=bg;padded[:,xpad:xpad+target_w]=arr
 return np.transpose(padded,(2,0,1))[None,...].copy()
def decode(logits):
 a=np.asarray(logits)
 if a.ndim==3:a=a[0]
 if a.shape[1]!=len(meta["alphabet"]) and a.shape[0]==len(meta["alphabet"]):a=a.T
 assert a.ndim==2 and a.shape[1]==len(meta["alphabet"])
 idx=a.argmax(-1); chars=[];prev=0
 for i in idx:
  if i and i!=prev:chars.append(meta["alphabet"][int(i)])
  prev=i
 return unicodedata.normalize("NFC","".join(chars))
result={"preregistration_sha256":sha(manifest.read_bytes()),"onnxruntime":ort.__version__,"numpy":np.__version__,"pack_sha256":sha(pack.read_bytes()),"model_files":{k:sha(v) for k,v in models.items()},"runs":[]}
for key,weights in models.items():
 opts=ort.SessionOptions();opts.intra_op_num_threads=2;opts.inter_op_num_threads=1
 start=time.perf_counter();sess=ort.InferenceSession(weights,sess_options=opts,providers=["CPUExecutionProvider"]);print(key,[(x.name,x.shape,x.type) for x in sess.get_inputs()],[(x.name,x.shape,x.type) for x in sess.get_outputs()],flush=True)
 assert len(sess.get_inputs())==1 and sess.get_providers()==["CPUExecutionProvider"]
 for variant in ("raw","split"):
  pages=[];elapsed=0
  for p in m["pages"]:
   imgpath=root/(p["name"]+".jpg");assert sha(imgpath.read_bytes())==p["scan_sha256"];im=Image.open(imgpath)
   rows=[];t0=time.perf_counter()
   for reg in p["regions"]:
    for line in reg["lines"]:
     crop=im.crop(line[variant]);x=tensor(crop);output=sess.run(None,{sess.get_inputs()[0].name:x})
     candidates=[a for a in output if np.asarray(a).ndim in (2,3) and len(meta["alphabet"]) in np.asarray(a).shape]
     assert len(candidates)==1,[(a.shape) for a in output]
     pred=decode(candidates[0]);rows.append({"region":reg["reading_order"],"line":line["index"],"type":reg["type"],"box":line[variant],"reference_sha256":sha(line["truth"].encode()),"raw":pred,"metrics":errors(line["truth"],pred)})
   dt=time.perf_counter()-t0;elapsed+=dt
   by_key={(r["region"],r["line"]):r["raw"] for r in rows}
   truth="\n".join(l["truth"] for r in p["regions"] for l in r["lines"])
   hyp="\n".join(r["raw"] for r in rows)
   targets=[]
   for target in p["semantic_targets"]:
    t=norm(target["token"]);actual=norm(by_key[target["region"],target["line"]]).split()
    targets.append({**target,"exact":t in actual,"no_combining":letters(t) in [letters(a) for a in actual]})
   metric=errors(truth,hyp);page={"name":p["name"],"metrics":metric,"line_micro":add_metrics([r["metrics"] for r in rows]),"target_exact":sum(t["exact"] for t in targets),"target_count":len(targets),"target_no_combining":sum(t["no_combining"] for t in targets),"targets":targets,"seconds":dt,"lines":rows};pages.append(page)
   print(key,variant,p["name"],len(rows),metric,"targets",page["target_exact"],"/",page["target_count"],round(dt,2),"s",flush=True)
  result["runs"].append({"model":key,"crop_variant":variant,"pages":pages,"page_micro":add_metrics([p["metrics"] for p in pages]),"line_micro":add_metrics([p["line_micro"] for p in pages]),"target_exact":sum(p["target_exact"] for p in pages),"target_count":sum(p["target_count"] for p in pages),"target_no_combining":sum(p["target_no_combining"] for p in pages),"elapsed":elapsed})
  print("RESULT",key,variant,result["runs"][-1]["page_micro"],flush=True)
 del sess
out=root/"church-slavonic-results-private.json";assert not out.exists();out.write_text(json.dumps(result,ensure_ascii=False,indent=2))
print("RESULT SHA",sha(out.read_bytes()),flush=True)
