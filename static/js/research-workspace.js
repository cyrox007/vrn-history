(() => {
    if (!document.getElementById('research-workspace')) return;
    let pending=false;
    function setup() {
        const box=document.querySelector('[data-workspace-source-search]');
        if(!box)return;
        box.hidden=false;
        const field=box.querySelector('input'), results=box.querySelector('select'), status=box.querySelector('[data-source-status]');
        box.querySelector('[data-source-find]').addEventListener('click',async()=>{
            const query=field.value.trim();if(!query)return;
            const url=new URL(box.closest('form').getAttribute('action'),location.href);url.searchParams.set('find_source',query);
            status.textContent='Поиск…';
            try {
                const response=await fetch(url,{credentials:'same-origin'});
                if(response.redirected){location.assign(response.url);return;}
                if(!response.ok)throw Error('Не удалось найти источник');
                const data=await response.json();
                if(query!==field.value.trim())return;
                results.replaceChildren(new Option('Выберите источник',''),...data.items.map(r=>new Option(r.label,r.id)));
                status.textContent=data.items.length?'Выберите нужный источник':'Ничего не найдено';
            } catch(error){status.textContent=error.message;}
        });
        results.addEventListener('change',()=>{box.closest('form').querySelector('[name="source_id"]').value=results.value;});
    }
    setup();
    document.addEventListener('submit',async event => {
        const form=event.target;
        if (!form.matches('[data-workspace-ajax]')) return;
        event.preventDefault();if(pending)return;pending=true;
        const root=document.getElementById('research-workspace');root.setAttribute('aria-busy','true');
        const button=event.submitter;
        if (button) button.disabled=true;
        const message=document.getElementById('workspace-message');
        message.textContent='Сохранение…';
        try {
            const endpoint=form.getAttribute('action');
            const response=await fetch(endpoint,{method:'POST',credentials:'same-origin',headers:{'X-Requested-With':'XMLHttpRequest'},body:new FormData(form)});
            if(response.redirected){location.assign(response.url);return;}
            const data=await response.json();
            if (!response.ok || !data.ok) throw new Error(data.error||'Не удалось сохранить');
            const refresh=await fetch(endpoint,{credentials:'same-origin'});
            if(refresh.redirected){location.assign(refresh.url);return;}
            const doc=new DOMParser().parseFromString(await refresh.text(),'text/html');
            const next=doc.querySelector('#research-workspace');
            if(!refresh.ok||!next)throw Error('Изменения сохранены; обновите страницу для проверки');
            root.replaceWith(next);history.replaceState(null,'',refresh.url);setup();
            const updated=next.querySelector('#workspace-message');updated.textContent=data.one_time_code?'Одноразовый код привязки (5 минут, не передавайте посторонним): '+data.one_time_code:'Изменения сохранены';updated.setAttribute('tabindex','-1');updated.focus();
        } catch(error) {
            message.textContent=error.message||'Ошибка связи';message.setAttribute('role','alert');
            if(button)button.disabled=false;
        }finally{pending=false;root.removeAttribute('aria-busy');}
    });
})();
