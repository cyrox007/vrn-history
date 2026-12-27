from pathlib import Path
from bs4 import BeautifulSoup
from PIL import Image
import hashlib,json,unicodedata
root=Path(__file__).parent
samples=[
 ("arseny-1798-p7","1041833520",7,"Житие Арсения Тверского, Москва, Синодальная типография, 1798"),
 ("mikhail-1798-p9","1041833245",9,"Житие Михаила Тверского, Москва, Синодальная типография, 1798"),
 ("prolog-1890-p5","884734420",5,"Пролог, Санкт-Петербург, Синодальная типография, ок.1890"),
 ("menaion-1914-p9","1040834914",9,"Минея праздничная, Москва, Синодальная типография, 1914"),
]
semantic={
 "arseny-1798-p7": [(0,0,"А҆рсе́нїй"),(0,1,"Тферѝ"),(2,0,"ѳ҃і,")],
 "mikhail-1798-p9": [(0,15,"Па́ѵелъ,")],
 "prolog-1890-p5": [(0,0,"ма́ртъ"),(0,0,"л҃а."),(0,2,"є҆ѵдокі́и."),(0,3,"траїа́на,"),(0,3,"самарі́и"),(0,7,"ѳеодо́томъ"),(0,12,"фїлостра́та,")],
 "menaion-1914-p9": [(0,0,"септе́мврїа"),(0,0,"а҃_й"),(0,2,"сѷмеѡ́на"),(0,23,"назаре́тѣ")],
}
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def n(s): return unicodedata.normalize("NFC",s)
out={"protocol":"2026-12-26 #73 fixed source-derived word bounding box union versus adjacent-line midpoint clipping only for monotonically ordered centers (otherwise unchanged boundary); no OCR or tuning before freeze; whole page inference unsupported by line recognizer; all GT lines included, per-region results; raw CTC only FP32+INT8 not published cascade; no language model or normalization except NFC and whitespace collapse, source U+00AC kept; no corpus/training overlap guarantee; compare exact tokens and letters-only separately; private local test only",
"model":{"repository":"Typolith/cu-synodal","revision":"1edd5bba3b08603c4682828c1965b9d844069947","pack_sha256":"e9fcd97ea3dc36b52f3e1a7c202cdacd2bcc29e8592dae8a48ee560eba48f08a","license":"CC-BY-NC-SA-4.0, local non-commercial research evaluation"},
"excluded":[{"sample":"prolog-1890-p6","status":"DONE, not GT","reason":"excluded before any inference"}],"pages":[]}
for name,ppn,num,title in samples:
 html=root/(name+".html"); jpg=root/(name+".jpg")
 soup=BeautifulSoup(html.read_text(),"html.parser")
 assert "Status: GT" in soup.get_text(" ",strip=True)
 url=soup.select_one("[data-image-url]")["data-image-url"]
 assert url==f"https://content.staatsbibliothek-berlin.de/dms/PPN{ppn}/2400/0/{num:08}.jpg"
 w,h=Image.open(jpg).size; assert w==2400
 page={"name":name,"title":title,"ppn":ppn,"digital_page":num,"gt_url":f"https://slavistik-portal.de/en/datenpool/ksl-db.html?data={ppn}&page={num}","gt_status":"GT","scan_url":url,"scan_sha256":sha(jpg),"html_sha256":sha(html),"image_size":[w,h],"regions":[]}
 for region in soup.select(".ksl-region"):
  rid=int(region["data-reading-order"])
  reg={"id":region["data-region-id"],"reading_order":rid,"type":region["class"][-1],"lines":[]}
  for i,l in enumerate(region.select(".ksl-text-line")):
   words=l.select(".ksl-word")
   assert words and all(x.get("data-bbox") for x in words)
   boxes=[tuple(map(int,x["data-bbox"].split(","))) for x in words]
   x0,y0,x1,y1=min(b[0] for b in boxes),min(b[1] for b in boxes),max(b[2] for b in boxes),max(b[3] for b in boxes)
   assert 0<=x0<x1<=w and 0<=y0<y1<=h,(name,rid,i,(x0,y0,x1,y1),w,h)
   text=l.get_text(" ",strip=True)
   reg["lines"].append({"index":i,"truth":text,"raw":[x0,y0,x1,y1],"derived":sum(x.get("data-derived")=="true" for x in words),"word_count":len(words)})
  centers=[(l["raw"][1]+l["raw"][3])/2 for l in reg["lines"]]
  for i,l in enumerate(reg["lines"]):
   x0,y0,x1,y1=l["raw"]
   # Fixed overlap partition at adjacent line centers; no tuning. No x crop to adjacent columns.
   low=int((centers[i-1]+centers[i])/2) if i and centers[i-1]<centers[i] else y0
   high=int((centers[i]+centers[i+1])/2) if i+1<len(centers) and centers[i]<centers[i+1] else y1
   l["split"]=[x0,max(y0,low),x1,min(y1,high)]
   assert l["split"][1]<l["split"][3]
  page["regions"].append(reg)
 for r,i,t in semantic[name]:
  assert n(t) in n(page["regions"][r]["lines"][i]["truth"]).split(),(name,r,i,t)
 page["semantic_targets"]=[{"region":r,"line":i,"token":t} for r,i,t in semantic[name]]
 out["pages"].append(page)
p=root/"preregistered-gt.json"
assert not p.exists(),"pre-registration must be immutable"
p.write_text(json.dumps(out,ensure_ascii=False,indent=2))
print("PREREGISTERED",sha(p))
for p in out["pages"]:
 print(p["name"],p["image_size"],sum(len(r["lines"]) for r in p["regions"]),p["scan_sha256"])
