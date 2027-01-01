(() => {
    'use strict';
    const root=document.querySelector('[data-dictionary-tips]');
    if(!root)return;
    const links=[...document.querySelectorAll('[data-article-copy-body] .article-dictionary-link')];
    let open=null, touchArmed=null, pointer='mouse';
    const tooltip = link => {
        const node=document.getElementById(link.getAttribute('aria-describedby'));
        return node && root.contains(node) ? node : null;
    };
    function hide() {
        if(open)tooltip(open)?.setAttribute('hidden','');
        open=null;touchArmed=null;
    }
    function show(link) {
        const tip=tooltip(link);if(!tip)return;
        if(open!==link)hide();
        open=link;tip.hidden=false;
        const rect=link.getBoundingClientRect();
        tip.style.left=Math.max(12,Math.min(rect.left,innerWidth-tip.offsetWidth-12))+'px';
        tip.style.top=Math.max(12,rect.bottom+8+tip.offsetHeight<=innerHeight ? rect.bottom+8 : rect.top-tip.offsetHeight-8)+'px';
    }
    for(const link of links){
        link.addEventListener('focus',()=>show(link));
        link.addEventListener('blur',hide);
        link.addEventListener('pointerenter',event=>{if(event.pointerType==='mouse')show(link);});
        link.addEventListener('pointerleave',event=>{if(event.pointerType==='mouse'&&document.activeElement!==link)hide();});
        link.addEventListener('pointerdown',event=>{pointer=event.pointerType;});
        link.addEventListener('click',event=>{
            if(event.detail===0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)return; // keyboard retains link navigation
            if((event.pointerType||pointer)==='touch' && touchArmed!==link){
                event.preventDefault();show(link);touchArmed=link;
            }
        });
    }
    document.addEventListener('keydown',event=>{if(event.key==='Escape'&&open){hide();event.preventDefault();}});
    // Mobile tooltip may scroll if its definition is longer than the available
    // viewport. Keep the link focused and do not dismiss on interacting with
    // that tooltip; outside clicks and Escape retain their existing semantics.
    root.addEventListener('pointerdown',event=>{
        if(open&&tooltip(open)?.contains(event.target))event.preventDefault();
    });
    document.addEventListener('pointerdown',event=>{
        if(open&&!open.contains(event.target)&&!tooltip(open)?.contains(event.target))hide();
    });
    window.addEventListener('scroll',()=>{if(open)show(open);},{passive:true});
    window.addEventListener('resize',()=>{if(open)show(open);});
})();
