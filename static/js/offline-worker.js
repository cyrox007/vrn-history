/* Explicitly installed offline reader only. No wildcard/catch-all network cache. */
// Branding v3: refresh the cached reader HTML on the next online worker update.
// The offline shell cache and saved-article database identity remain unchanged.
const CACHE='vrn-public-offline-shell-v3';
const PATHS=['/offline/','/static/js/offline-reading.js','/static/css/offline-reading.css'];
const origin=self.location.origin;
self.addEventListener('install',event=>event.waitUntil((async()=>{
    const cache=await caches.open(CACHE);
    for(const path of PATHS){
        const url=new URL(path,origin).href;
        const response=await fetch(url,{credentials:'omit',cache:'reload',redirect:'error'});
        if(!response.ok||response.redirected||response.url!==url)throw Error('Reader asset unavailable');
        await cache.put(url,response);
    }
    await self.skipWaiting();
})()));
self.addEventListener('activate',event=>event.waitUntil((async()=>{
    for(const key of await caches.keys())if(key.startsWith('vrn-public-offline-shell-')&&key!==CACHE)await caches.delete(key);
    await self.clients.claim();
})()));
self.addEventListener('fetch',event=>{
    const req=event.request,url=new URL(req.url);
    // Never intercept credentials-bearing admin/auth routes, ordinary SSR,
    // media, AJAX/POST, the snapshot API or other origins.
    if(req.method!=='GET'||url.origin!==origin||url.search||!PATHS.includes(url.pathname))return;
    if(url.pathname==='/offline/'&&req.mode!=='navigate')return;
    event.respondWith((async()=>{
        const cache=await caches.open(CACHE);const cached=await cache.match(url.href);
        return cached||fetch(url.href,{credentials:'omit',cache:'no-store',redirect:'error'});
    })());
});
