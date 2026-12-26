(() => {
    'use strict';
    const DB='vrn-public-offline-v1', STORE='articles', SCHEMA='vrn-public-text-v1';
    const TTL=72*60*60*1000, MAX=20, MAX_BYTES=1024*1024, TOTAL=10*MAX_BYTES;
    const reader=document.querySelector('[data-offline-reader]');
    const encoder=new TextEncoder();
    const generationKey='vrn-public-offline-generation';
    const generation=()=>{try{return localStorage.getItem(generationKey)||'';}catch(_){return '';}};
    const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('vrn-public-offline-v1'):null;
    const notice=message=>{const el=document.querySelector('[data-offline-status]');if(el)el.textContent=message;};
    function openDB(){return new Promise((resolve,reject)=>{
        const req=indexedDB.open(DB,1);req.onupgradeneeded=()=>req.result.createObjectStore(STORE,{keyPath:'slug'});req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(Error('Локальное хранилище недоступно'));
    });}
    function valid(packet,slug){
        if(!packet||packet.schema!==SCHEMA||packet.slug!==slug||typeof slug!=='string'||!slug||slug.length>255||typeof packet.title!=='string'||typeof packet.text!=='string'||typeof packet.url!=='string'||!Number.isSafeInteger(packet.issued_at)||!Number.isSafeInteger(packet.expires_at))return false;
        if(packet.expires_at<=Date.now()||packet.issued_at>Date.now()+300000||packet.expires_at-packet.issued_at!==TTL)return false;
        try{const u=new URL(packet.url,location.origin);if(u.origin!==location.origin||!u.pathname.startsWith('/article/')||u.search||u.hash)return false;}catch(_){return false;}
        return encoder.encode(packet.text).length<=MAX_BYTES&&encoder.encode(packet.title).length<=4096;
    }
    function stored(packet){return valid(packet,packet?.slug)?{schema:SCHEMA,slug:packet.slug,title:packet.title,text:packet.text,url:packet.url,issued_at:packet.issued_at,expires_at:packet.expires_at}:null;}
    async function transaction(mode,work){const db=await openDB();return new Promise((resolve,reject)=>{
        const tx=db.transaction(STORE,mode),store=tx.objectStore(STORE);let result,error;
        tx.oncomplete=()=>{db.close();resolve(result);};tx.onabort=tx.onerror=()=>{db.close();reject(error||Error('Не удалось изменить локальное хранилище'));};
        try{work(store,value=>result=value,message=>{error=Error(message);tx.abort();});}catch(e){error=e;tx.abort();}
    });}
    async function all(){return transaction('readwrite',(store,done)=>{const req=store.getAll();req.onsuccess=()=>{
        const items=[];for(const packet of req.result){const value=stored(packet);if(value)items.push(value);else store.delete(packet.slug);}done(items.sort((a,b)=>a.title.localeCompare(b.title,'ru')));
    };});}
    async function put(packet,expected=generation()){const value=stored(packet);if(!value)throw Error('Недопустимый или устаревший снимок');
        return transaction('readwrite',(store,done,fail)=>{const req=store.getAll();req.onsuccess=()=>{
            if(generation()!==expected){fail('Локальные данные были очищены');return;}
            let count=0,bytes=encoder.encode(JSON.stringify(value)).length;
            for(const old of req.result){const validOld=stored(old);if(!validOld){store.delete(old.slug);continue;}if(old.slug===value.slug)continue;count++;bytes+=encoder.encode(JSON.stringify(validOld)).length;}
            if(count>=MAX||bytes>TOTAL){fail('Предел локального хранения: 20 статей, 10 МиБ. Удалите ненужные записи.');return;}store.put(value);done(value);
        };});}
    async function remove(slug){await transaction('readwrite',(store,done)=>{store.delete(slug);done();});}
    async function clear(){try{localStorage.setItem(generationKey,Date.now()+'-'+Math.random());}catch(_){}await transaction('readwrite',(store,done)=>{store.clear();done();});channel?.postMessage({type:'clear'});}
    async function snapshot(slug){
        const url=new URL('/offline/v1/articles/'+encodeURIComponent(slug),location.origin);
        const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),6000);
        try{
            const response=await fetch(url.href,{credentials:'omit',cache:'no-store',redirect:'error',signal:controller.signal});
            if([401,403,404,410,413,422].includes(response.status))return {withdrawn:true};
            if(!response.ok||response.redirected||response.url!==url.href||response.headers.get('X-Offline-Public-Snapshot')!=='v1'||!response.headers.get('Content-Type')?.startsWith('application/json'))throw Error('Обновление недоступно');
            const packet=await response.json();if(!valid(packet,slug))throw Error('Некорректный публичный снимок');return {packet};
        }finally{clearTimeout(timer);}
    }
    async function enable(){
        if(!('serviceWorker' in navigator)||!('indexedDB' in window)||!window.isSecureContext)throw Error('Для офлайн-чтения требуется поддерживаемый браузер и HTTPS');
        const existing=await navigator.serviceWorker.getRegistration('/');
        if(existing?.active&&new URL(existing.active.scriptURL).pathname!=='/offline/sw.js')throw Error('На сайте уже работает другой сервис-воркер');
        if(existing?.active&&await caches.match(new URL('/offline/',location.origin).href,{cacheName:'vrn-public-offline-shell-v3'}))return;
        if(existing?.active)await existing.unregister();
        await navigator.serviceWorker.register('/offline/sw.js',{scope:'/'});
        const ready=await Promise.race([navigator.serviceWorker.ready,new Promise((_,reject)=>setTimeout(()=>reject(Error('Офлайн-приложение не готово')),10000))]);
        if(!ready.active||new URL(ready.active.scriptURL).pathname!=='/offline/sw.js'||!await caches.match(new URL('/offline/',location.origin).href,{cacheName:'vrn-public-offline-shell-v3'}))throw Error('Офлайн-оболочка не готова');
    }
    let pending=false;
    for(const button of document.querySelectorAll('[data-offline-save]'))button.addEventListener('click',async()=>{
        if(pending)return;pending=true;button.disabled=true;
        try{const expected=generation();notice('Сохранение…');await enable();const result=await snapshot(button.dataset.offlineSave);if(!result.packet)throw Error('Материал больше недоступен для сохранения');await put(result.packet,expected);notice('Текст сохранён для чтения офлайн (до 72 часов).');button.textContent='Обновить офлайн-копию';}
        catch(e){notice(e.message||'Не удалось сохранить текст');}finally{pending=false;button.disabled=false;}
    });
    // Logout must not cache or proxy auth. Clear only this public-reader store,
    // not editor drafts, other site storage, cookies or application caches.
    for(const form of document.querySelectorAll('[data-offline-clear-logout]'))form.addEventListener('submit',async event=>{
        if(!('indexedDB' in window))return;event.preventDefault();
        try{await Promise.race([clear(),new Promise(resolve=>setTimeout(resolve,1500))]);}catch(_){}finally{HTMLFormElement.prototype.submit.call(form);}
    });
    if(!reader)return;
    const list=reader.querySelector('[data-offline-list]'),article=reader.querySelector('[data-offline-article]');
    let readSerial=0;
    function hide(){article.hidden=true;reader.querySelector('[data-offline-title]').textContent='';reader.querySelector('[data-offline-body]').textContent='';}
    async function render(){const serial=++readSerial,items=await all();if(serial!==readSerial)return;list.replaceChildren();hide();
        for(const row of items){const li=document.createElement('li'),link=document.createElement('a'),del=document.createElement('button');link.href='#'+encodeURIComponent(row.slug);link.textContent=row.title;del.type='button';del.textContent='Удалить';del.setAttribute('aria-label','Удалить '+row.title);del.onclick=async()=>{await remove(row.slug);await render();};li.append(link,del);list.append(li);}
        if(!items.length){const li=document.createElement('li');li.textContent='Сохранённых статей нет.';list.append(li);}
        let slug;try{slug=decodeURIComponent(location.hash.slice(1));}catch(_){return;}
        const row=items.find(r=>r.slug===slug);if(row){reader.querySelector('[data-offline-title]').textContent=row.title;reader.querySelector('[data-offline-body]').textContent=row.text;reader.querySelector('[data-offline-expiry]').textContent='Снимок опубликованного текста; действует до '+new Date(row.expires_at).toLocaleString('ru-RU');reader.querySelector('[data-offline-original]').href=row.url;article.hidden=false;}
    }
    let checking=false;
    async function refresh(){
        if(checking)return;
        checking=true;hide();notice('Проверка актуальности…');
        let unavailable=false,withdrawn=0,writeFailures=0;
        try{
            const expected=generation(),items=await all();
            for(const row of items){
                if(generation()!==expected)break;
                if(navigator.onLine===false){unavailable=true;break;}
                let result;
                // Ошибка этого снимка не подтверждает отзыв и не отменяет
                // проверку оставшейся библиотеки. Старый TTL не продлевается.
                try{result=await snapshot(row.slug);}
                catch(_){unavailable=true;continue;}
                if(generation()!==expected)break;
                try{
                    if(result.withdrawn){await remove(row.slug);withdrawn++;}
                    else if(result.packet){
                        try{await put(result.packet,expected);}
                        catch(_){
                            if(generation()!==expected)break;
                            // A valid 200 is not revocation. An aborted
                            // write leaves the previous committed packet/TTL
                            // intact; render() still removes expired copies.
                            writeFailures++;
                        }
                    }
                }catch(_){unavailable=true;}
            }
            await render();
            const removed=withdrawn?'Недоступные или отозванные материалы удалены: '+withdrawn+'.':'';
            const messages=[];
            if(unavailable)messages.push('Не все сохранённые материалы удалось проверить. Для непроверенных записей отзыв публикации неизвестен; доступны только неистёкшие локальные снимки.');
            if(writeFailures)messages.push('Не удалось записать обновлённые снимки: '+writeFailures+'. Доступны только прежние неистёкшие копии этих материалов; срок хранения не продлён.');
            if(removed)messages.push(removed);
            notice(messages.join(' ')||'Доступность сохранённых материалов проверена.');
        }catch(e){hide();notice(e.message||'Локальное хранилище недоступно');}
        finally{checking=false;}
    }
    reader.querySelector('[data-offline-enable]').onclick=async()=>{try{await enable();notice('Офлайн-приложение готово. Сохраняйте статьи с их страниц.');}catch(e){notice(e.message);}};
    reader.querySelector('[data-offline-refresh]').onclick=refresh;
    reader.querySelector('[data-offline-clear]').onclick=async()=>{try{await clear();await render();notice('Сохранённые тексты удалены.');}catch(e){notice(e.message);}};
    let prompt=null;const install=reader.querySelector('[data-offline-install]');window.addEventListener('beforeinstallprompt',event=>{event.preventDefault();prompt=event;install.hidden=false;});install.onclick=async()=>{if(prompt){await prompt.prompt();prompt=null;install.hidden=true;}};
    window.addEventListener('hashchange',()=>{if(!checking)render().catch(()=>hide());});window.addEventListener('online',refresh);window.addEventListener('offline',()=>{notice('Нет сети. Отзыв публикаций нельзя проверить до восстановления связи.');render().catch(()=>hide());});
    document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
    channel?.addEventListener('message',event=>{if(event.data?.type==='clear'){hide();render().catch(()=>hide());notice('Сохранённые тексты удалены на этом устройстве.');}});
    // Expiration is checked on every read and while an open offline article
    // remains displayed; no network polling is done.
    setInterval(()=>{if(!checking)render().catch(()=>hide());},60000);
    refresh();
})();
