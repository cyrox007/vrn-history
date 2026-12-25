/* Progressive enhancement: ordinary GET/POST remain usable without JavaScript. */
(() => {
    'use strict';
    let pending = false;
    async function update(url,options={}) {
        if(pending)return;
        pending=true;
        const panel=document.querySelector('#dictionary-panel, #geography-panel');
        panel?.setAttribute('aria-busy','true');
        try {
            const response=await fetch(url,{...options,credentials:'same-origin',headers:{'X-Requested-With':'XMLHttpRequest'}});
            const doc=new DOMParser().parseFromString(await response.text(),'text/html');
            const next=doc.querySelector('#dictionary-panel, #geography-panel');
            if(!next){location.assign(response.url);return;}
            panel.replaceWith(next);history.replaceState(null,'',response.url);
            const message=doc.querySelector('.flashes .flash');
            if(message){const notice=document.createElement('p');notice.setAttribute('role','status');notice.textContent=message.textContent;next.prepend(notice);}
            const heading=next.querySelector('h1');heading?.setAttribute('tabindex','-1');heading?.focus();
        } catch(_) {
            const notice=document.createElement('p');notice.setAttribute('role','alert');notice.textContent='Не удалось обновить страницу. Проверьте соединение и текущее состояние перед повтором.';
            panel?.prepend(notice);
        } finally {pending=false;panel?.removeAttribute('aria-busy');}
    }
    document.addEventListener('submit',event=>{
        const form=event.target;
        if(!form.matches('form[data-dictionary-ajax], form[data-geography-ajax]')||!window.fetch)return;
        event.preventDefault();
        const data=new FormData(form,event.submitter);
        if(form.method.toLowerCase()==='get'){const url=new URL(form.getAttribute('action')||location.href,location.href);url.search=new URLSearchParams(data).toString();update(url);}
        else update(new URL(form.getAttribute('action')||location.href,location.href),{method:'POST',body:data});
    });
    document.addEventListener('click',event=>{
        const link=event.target.closest('a[data-dictionary-ajax], a[data-geography-ajax]');
        if(!link||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||event.button!==0)return;
        event.preventDefault();update(link.href);
    });
})();
