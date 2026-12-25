"""Локатор исследовательского фрагмента без служебных маркеров в HTML."""
import hashlib
import json
from collections import Counter
from bs4 import BeautifulSoup


def normalized(value):
    return " ".join((value or "").split())


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def text_blocks(soup):
    names={"p","li","blockquote","h1","h2","h3","h4","h5","h6","td","th","pre","div"}
    return [node for node in soup.find_all(names) if not node.find(names)] or [soup]


def fragment_locations(html, fragment):
    soup=BeautifulSoup(html or "", "html.parser")
    for node in soup(["script","style"]):node.decompose()
    return block_locations(text_blocks(soup), fragment)


def block_locations(blocks, fragment, *, max_results=None):
    texts=[normalized(node.get_text("",strip=False)) for node in blocks]
    counts=Counter(texts)
    needle=normalized(fragment)
    result=[]
    if not needle:return result
    for i,(node,body) in enumerate(zip(blocks,texts)):
        start=0;number=0
        while (position:=body.find(needle,start))!=-1:
            anchor=node.get("id") if hasattr(node,"get") else None
            identity=[digest(body),number,anchor]
            if counts[body]>1:
                identity.extend([digest(texts[i-1]) if i else None,digest(texts[i+1]) if i+1<len(texts) else None])
            result.append({"key":digest(identity),"block_hash":digest(body),"occurrence_in_block":number,
                "anchor":anchor,"before":body[max(0,position-80):position],
                "after":body[position+len(needle):position+len(needle)+80],"block_hint":i})
            if max_results is not None and len(result)>max_results:return result
            number+=1;start=position+len(needle)
    return result


def locate_fragment(html,fragment,locator=None,occurrence=None):
    locations=fragment_locations(html,fragment)
    if locator is not None:
        matches=[item for item in locations if item["key"]==locator.get("key")]
        return matches[0] if len(matches)==1 else None
    if occurrence is not None:
        if type(occurrence) is not int or not 0<=occurrence<len(locations):return None
        candidate=locations[occurrence]
        return candidate if sum(item["key"]==candidate["key"] for item in locations)==1 else None
    return locations[0] if len(locations)==1 else None
