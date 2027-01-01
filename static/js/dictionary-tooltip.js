(() => {
    'use strict';
    const root=document.querySelector('[data-dictionary-tips]');
    if(!root)return;
    const links=[...document.querySelectorAll('[data-article-copy-body] .article-dictionary-link')];
    let open=null, touchArmed=null, pendingTouch=null, pointer='mouse';
    const tooltip = link => {
        const node=document.getElementById(link.getAttribute('aria-describedby'));
        return node && root.contains(node) ? node : null;
    };
    function hide() {
        if(open)tooltip(open)?.setAttribute('hidden','');
        open=null;touchArmed=null;
    }
    const mobile = window.matchMedia('(max-width: 768px)');
    function positionMobile(tip, rect) {
        // Start from the approved fixed position above the bottom navigation.
        // Only move the tooltip when it actually intersects its own trigger.
        tip.style.removeProperty('--dictionary-tip-bottom');
        tip.style.removeProperty('--dictionary-tip-available');
        const box=tip.getBoundingClientRect();
        if(box.bottom<=rect.top||box.top>=rect.bottom||box.right<=rect.left||box.left>=rect.right)return;
        const gap=12;
        const top=Math.max(0,document.querySelector('.sub_header')?.getBoundingClientRect().bottom||0)+gap;
        const bottom=Math.min(innerHeight,document.querySelector('.mobile-nav')?.getBoundingClientRect().top??innerHeight)-gap;
        const above=Math.max(0,rect.top-gap-top);
        const below=Math.max(0,bottom-rect.bottom-gap);
        // Prefer above the term; if it is near the top, use the larger clear
        // space below. Limit the height so scrolling never covers the link.
        if(above>=Math.min(tip.offsetHeight,48)||above>=below){
            tip.style.setProperty('--dictionary-tip-bottom',`${Math.max(innerHeight-bottom,innerHeight-rect.top+gap)}px`);
            tip.style.setProperty('--dictionary-tip-available',`${above}px`);
        }else{
            tip.style.setProperty('--dictionary-tip-available',`${below}px`);
        }
    }
    function show(link) {
        const tip=tooltip(link);if(!tip)return;
        if(open!==link)hide();
        open=link;tip.hidden=false;
        const rect=link.getBoundingClientRect();
        if(mobile.matches){positionMobile(tip,rect);return;}
        tip.style.removeProperty('--dictionary-tip-bottom');
        tip.style.removeProperty('--dictionary-tip-available');
        tip.style.left=Math.max(12,Math.min(rect.left,innerWidth-tip.offsetWidth-12))+'px';
        tip.style.top=Math.max(12,rect.bottom+8+tip.offsetHeight<=innerHeight ? rect.bottom+8 : rect.top-tip.offsetHeight-8)+'px';
    }
    for(const link of links){
        // A touch focuses the anchor before its synthesized click. Opening a
        // pointer-interactive tooltip in that interval can retarget the click.
        // Keyboard/mouse focus remain unchanged; touch opens on the first click.
        link.addEventListener('focus',()=>{if(pendingTouch!==link)show(link);});
        link.addEventListener('blur',()=>{if(pendingTouch===link)pendingTouch=null;hide();});
        link.addEventListener('pointerenter',event=>{if(event.pointerType==='mouse')show(link);});
        link.addEventListener('pointerleave',event=>{if(event.pointerType==='mouse'&&document.activeElement!==link)hide();});
        link.addEventListener('pointerdown',event=>{
            pointer=event.pointerType;
            pendingTouch=pointer==='touch'?link:null;
        });
        link.addEventListener('pointercancel',()=>{if(pendingTouch===link)pendingTouch=null;});
        link.addEventListener('click',event=>{
            pendingTouch=null;
            if(event.detail===0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)return; // keyboard retains link navigation
            if((event.pointerType||pointer)==='touch' && touchArmed!==link){
                event.preventDefault();show(link);touchArmed=link;
            }
        });
    }
    document.addEventListener('keydown',event=>{pendingTouch=null;if(event.key==='Escape'&&open){hide();event.preventDefault();}});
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
