const { chromium, firefox } = require(process.env.PW_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {join} = require('node:path');
const host='http://127.0.0.1:'+ (process.env.FIXTURE_PORT || '48983');
const prefix='/x321/dashboard';
const proof=(f)=>join(__dirname,f);
const synthetic=(url)=>url.startsWith(host) || url.startsWith('data:') || url.startsWith('blob:');
async function intercept(context) {
  await context.route('**/*',async route=>{
    const url=route.request().url();
    if(synthetic(url)) return route.continue();
    for(const [regex,file,type] of [
      [/https:\/\/code.jquery.com.*\.js/,'jquery.js','application/javascript'],
      [/https:\/\/cdn.jsdelivr.net.*quill.*\.js/,'quill.js','application/javascript'],
      [/https:\/\/cdn.jsdelivr.net.*quill.*\.css/,'quill.css','text/css'],
      [/https:\/\/cdn.jsdelivr.net.*select2.*\.js/,'select2.js','application/javascript'],
    ]) if(regex.test(url)) return route.fulfill({path:proof(file),contentType:type});
    return route.abort();
  });
}
async function check(browser, engine, viewport, fixture, id) {
  const view={viewport:{width:viewport,height:viewport<600?844:1000},hasTouch:viewport<600};
  const context=await browser.newContext(view); await intercept(context);
  const markerName='articleFootnote';
  const checks=[];
  const failed=[];
  const page=await context.newPage(); page.setDefaultTimeout(30000);
  const edit=host+prefix+'/article/'+id+'/edit?editor_user_id='+fixture.editor;
  const details=host+'/__acceptance__/article/'+id;
  page.on('pageerror',error=>failed.push(String(error)));
  try {
    assert.equal((await page.goto(edit,{waitUntil:'domcontentloaded'})).status(),200);
    await page.locator('[name=username_or_email]').fill('fixture-editor');
    await page.locator('[name=password]').fill('isolated-fixture-editor');
    const loginPost=page.waitForResponse(r=>r.request().method()==='POST'&&r.status()===302);
    await page.locator('form button[type=submit]').first().click();
    await loginPost;
    assert.equal((await page.goto(edit,{waitUntil:'domcontentloaded'})).status(),200);
    const editor=page.locator('.ql-editor'), markers=editor.locator('sup.ql-article-footnote');
    const footnote=page.getByRole('button',{name:'Вставить сноску',exact:true});
    await footnote.waitFor();
    assert.equal(await markers.count(),1);
    assert.equal(await markers.first().getAttribute('data-citation-key'),fixture.checks[id].key);
    const readHTML=async()=>page.evaluate(()=>{
      const form=document.querySelector('#article-editor-form');
      const q=Quill.find(document.querySelector('#article-content-editor'));
      return form.articleFootnotes.serialize(q);
    });
    assert.equal(await readHTML(),fixture.checks[id].html);
    checks.push('real Flask login and untouched enriched legacy HTML unchanged');
    // Use Quill's normal user paste path for a structured edit. Locate a
    // real selection in the inserted styled text, then add a source via UI.
    const styled='<p><strong>Новый жирный текст</strong> <em>Новый курсив</em> <a href="https://archive.example.test/new">Новая ссылка</a></p><blockquote>Новая цитата</blockquote><ol><li>Новый пункт</li></ol><p>Конец дополнения.</p>';
    await page.evaluate(html=>{
      const q=Quill.find(document.querySelector('#article-content-editor'));
      q.history.cutoff();
      q.clipboard.dangerouslyPasteHTML(q.getLength()-1,'<p><br></p>'+html,'user');
      q.history.cutoff();
      const needle='Новый жирный текст';
      let index=0, found=false;
      for(const op of q.getContents().ops) {
        if(typeof op.insert==='string' && op.insert.includes(needle)) {
          q.setSelection(index+op.insert.indexOf(needle),needle.length,'user'); found=true; break;
        }
        index+=typeof op.insert==='string'?op.insert.length:1;
      }
      if(!found) throw Error('paste did not create selection');
    },styled);
    function bibliography() { return page.locator('#source-rows > .research-source-row'); }
    const beforeCount=await bibliography().count();
    const beforeMarkerEdit=await readHTML();
    for (const token of ['Исходное выделение','Новый жирный текст','Новый курсив','Новая цитата','Новый пункт','Том 2']) assert.ok(beforeMarkerEdit.includes(token),token);
    await footnote.click();
    await page.locator('[data-footnote-field=title]').fill('Проверочный источник нового примечания');
    await page.locator('[data-footnote-field=pages]').fill('92');
    await page.locator('[data-footnote-field=note]').fill('Стендовая заметка о происхождении');
    await page.locator('[data-footnote-save]').click();
    assert.equal(await markers.count(),2);
    assert.equal(await bibliography().count(),beforeCount+1);
    const key=await markers.last().getAttribute('data-citation-key');
    assert.notEqual(key,fixture.checks[id].key);
    assert.equal(await bibliography().last().locator('[name=source_pages]').inputValue(),'92');
    assert.match(await readHTML(),/Новый жирный текст/);
    await page.keyboard.press('Control+z');
    assert.equal(await markers.count(),1);
    assert.equal(await bibliography().count(),beforeCount);
    assert.equal(await readHTML(),beforeMarkerEdit);
    await page.keyboard.press('Control+Shift+z');
    assert.equal(await markers.count(),2);
    assert.equal(await markers.last().getAttribute('data-citation-key'),key);
    assert.equal(await bibliography().count(),beforeCount+1);
    assert.equal(await bibliography().last().locator('[name=source_pages]').inputValue(),'92');
    checks.push('rich pasted body and selected-text footnote; keyboard Undo/Redo restores marker and source together');

    const autosaveResponse=page.waitForResponse(r=>r.url().includes('/article/autosave')&&r.request().method()==='POST', {timeout:28000});
    // The regular 15s autosave interval runs; do not mock requests or change visibility.
    const draftResponse=await autosaveResponse;
    assert.equal(draftResponse.status(),200);
    const requestBody=draftResponse.request().postData();
    assert.ok(requestBody.includes(key));
    assert.ok(requestBody.includes('Стендовая заметка'));
    const uncommitted=await (await page.request.get(details)).json();
    assert.equal(uncommitted.html,fixture.checks[id].html);
    await page.reload({waitUntil:'domcontentloaded'});
    await page.getByRole('button',{name:'Восстановить',exact:true}).click();
    assert.equal(await markers.count(),2);
    assert.equal(await markers.last().getAttribute('data-citation-key'),key);
    assert.equal(await bibliography().last().locator('[name=source_pages]').inputValue(),'92');
    checks.push('real HTTP autosave, reload, recovery of rich text, marker and source form');

    const saveResponse=page.waitForResponse(r=>r.url().includes('/article/'+id+'/edit')&&r.request().method()==='POST');
    await page.locator('#save-btn').click();
    assert.equal((await saveResponse).status(),302);
    await page.goto(edit,{waitUntil:'domcontentloaded'});
    assert.equal(await markers.count(),2);
    const state=await (await page.request.get(details)).json();
    assert.equal(state.status,'published');
    assert.equal(state.citations.length,2);
    assert.equal(state.citations[0].url,'https://archive.example.test/17');
    assert.equal(state.citations[0].key,fixture.checks[id].key);
    assert.equal(state.citations[1].key,key);
    assert.equal(state.citations[1].pages,'92');
    assert.ok(state.html.includes('Новый курсив'));
    assert.ok(state.html.includes('<table>'));
    assert.ok(state.html.includes('<blockquote>Новая цитата'));
    assert.ok(state.html.includes('href="https://archive.example.test/new"'));
    const publicPage=await context.newPage();
    await publicPage.goto(host+'/fixture/'+state.slug,{waitUntil:'domcontentloaded'});
    assert.equal(await publicPage.locator('.article-footnote > a').count(),2);
    assert.equal(await publicPage.locator('table').getByText('Том 2',{exact:true}).count(),1);
    const noteLink=publicPage.locator('.article-footnote > a').last();
    const fragment=await noteLink.getAttribute('href');
    assert.equal(await publicPage.locator(fragment).getByText('Проверочный источник нового примечания',{exact:false}).count(),1);
    assert.equal(await publicPage.locator(fragment+' a[href^="#footnote-ref"]').count(),1);
    checks.push('CSRF-valid editor publish, public structured markup, original and new footnotes and backlink');

    const sources = publicPage.locator('[aria-labelledby=sources-heading] > ol > li');
    assert.equal(await sources.count(),2);
    assert.ok((await sources.first().innerText()).includes('№ 17. Ч. офиц.'));
    assert.ok((await sources.first().innerText()).includes('С. 314'));
    const pop = publicPage.locator('#footnote-ref-1-1-preview');
    assert.ok((await pop.textContent()).includes('С. 314.'));
    assert.ok(!(await pop.textContent()).includes('URL:'));
    const quote = publicPage.locator('#article-citation-text');
    const printed = (await quote.innerText()).trim();
    assert.ok(printed.startsWith('Алексий (Петров), иером.'));
    assert.ok(printed.includes('// Церковная генеалогия. 01.05.2023.'));
    const canon = await publicPage.locator('link[rel=canonical]').getAttribute('href');
    assert.ok(printed.includes('URL: '+canon+' (дата обращения: '));
    const copy = publicPage.getByRole('button',{name:'Скопировать ссылку для цитирования'});
    if (engine==='chromium') {
      await context.grantPermissions(['clipboard-write','clipboard-read'],{origin:host});
      await copy.click();
      await publicPage.getByRole('status').filter({hasText:'Библиографическая ссылка скопирована.'}).waitFor();
      assert.equal(await publicPage.evaluate(()=>navigator.clipboard.readText()),printed);
    } else {
      // Firefox has no cross-browser Playwright read-clipboard permission;
      // keep the real UI and fixture its operating-system clipboard boundary.
      await publicPage.evaluate(()=>{
        Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.qaClipboard=text;}}});
      });
      await copy.click();
      await publicPage.getByRole('status').filter({hasText:'Библиографическая ссылка скопирована.'}).waitFor();
      assert.equal(await publicPage.evaluate(()=>window.qaClipboard),printed);
    }
    await publicPage.evaluate(()=>{
      Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async ()=>{throw Error('clipboard denied by test');}}});
    });
    await copy.click();
    await publicPage.getByRole('status').filter({hasText:'Ссылка выделена.'}).waitFor();
    assert.equal(await publicPage.evaluate(()=>String(window.getSelection()).trim()),printed);
    await publicPage.evaluate(()=>window.getSelection().removeAllRanges());
    const quoteBox=publicPage.locator('[data-article-citation]');
    assert.equal(await quoteBox.evaluate(x=>x.scrollWidth<=x.clientWidth+1),true);
    await quoteBox.screenshot({path:proof(engine+'-'+viewport+'-for-citation.png')});
    checks.push('full and short references, canonical own-paper citation with author/rank/date, clipboard and manual fallback');

    const oldPage=await context.newPage();
    await oldPage.goto(host+'/fixture/old-bibliography',{waitUntil:'domcontentloaded'});
    const oldSources=oldPage.locator('[aria-labelledby=sources-heading] > ol > li');
    assert.equal(await oldSources.count(),5);
    for(const [index,text] of [[0,'ГАВО. Ф. 1. Оп. 2. Д. 3.'],[1,'Книга епархии. 1899.'],[2,'Хроника <em>текст</em>'],[3,'17. Приложение'],[4,'Известная исходная подпись']]) {
      assert.ok((await oldSources.nth(index).innerText()).includes(text),text);
    }
    assert.equal(await oldSources.locator('em').count(),0);
    assert.equal(await oldSources.nth(2).getByRole('link',{name:'Цифровая копия'}).getAttribute('href'),'https://archive.example.test/Scan');
    assert.equal(await oldSources.nth(3).getByRole('link',{name:'Цифровая копия'}).getAttribute('href'),'https://archive.example.test/scan');
    assert.ok((await oldPage.locator('#article-citation-text').innerText()).startsWith('Старый материал без автора // Церковная генеалогия.'));
    assert.equal(await oldPage.locator('#footnotes-heading').count(),0);
    await oldPage.locator('[aria-labelledby=sources-heading]').screenshot({path:proof(engine+'-'+viewport+'-legacy-sources.png')});
    await oldPage.goto(host+'/fixture/no-bibliography',{waitUntil:'domcontentloaded'});
    assert.equal(await oldPage.locator('#sources-heading, #footnotes-heading').count(),0);
    assert.ok((await oldPage.locator('#article-citation-text').innerText()).startsWith('Публикация без источников //'));
    checks.push('legacy archive/book/periodical/incomplete and no-source/no-author articles; literal markup escaped, different files retained');


    const names=[
      ['with-patronymic','Александр Иванович Петров, иер.','Петров А. И., иер.'],
      ['without-patronymic','Александр Петров','Петров А.'],
      ['without-surname','Александр Иванович','Александр Иванович.'],
      ['monk-without-surname','Иона, монах','Иона, монах.'],
      ['rank-without-name','',''],
    ];
    for (const [slug,full,bib] of names) {
      await oldPage.goto(host+'/fixture/'+slug,{waitUntil:'domcontentloaded'});
      const visible=oldPage.locator('.article__author');
      const ld=await oldPage.locator('script[type="application/ld+json"]').evaluateAll(
        nodes=>nodes.map(node=>JSON.parse(node.textContent)).find(row=>row['@type']==='Article').author);
      if (full) {
        assert.equal((await visible.innerText()).replace(/\s+/gu,' ').trim(),'Автор: '+full);
        assert.equal(ld['@type'],'Person');
        assert.equal(ld.name,full);
      } else {
        assert.equal(await visible.count(),0);
        assert.equal(ld['@type'],'Organization');
      }
      const result=await oldPage.locator('#article-citation-text').innerText();
      assert.ok(result.startsWith((bib ? bib+' ' : '')+'Проверка имени автора //'),result);
      if(slug==='with-patronymic') {
        await visible.screenshot({path:proof(engine+'-'+viewport+'-author-patronymic.png')});
      }
    }
    checks.push('R01: full visible author matches JSON-LD, initials stay in citation; no invented names, patronymic, surname or stand-alone rank');
    const response=await page.request.post(host+'/__acceptance__/repeat/'+id);
    assert.equal(response.status(),200);
    const repeated=await response.json();
    assert.deepEqual(repeated.dry,repeated.apply);
    assert.equal(repeated.apply.total.links,0);
    assert.deepEqual(repeated.apply.sources,{created:0,reused:0});
    assert.equal(repeated.same_html_and_citation_data,true);
    assert.deepEqual(failed,[]);
    checks.push('repeat dry-run/apply adds no links/sources and leaves published HTML and citation rows byte-exact');
    return {engine,version:browser.version(),viewport,article:id,db:fixture.db,status:'PASS',checks};
  } finally { await context.close(); }
}

(async()=>{
  const ready=await fetch(host+'/__acceptance__/ready');
  assert.equal(ready.status,200);
  const fixture=await ready.json();
  const results=[];
  const select=process.env.FILTER_ENGINE;
  let index=0;
  for(const [name,type,path] of [['chromium',chromium,process.env.CHROMIUM],['firefox',firefox,process.env.FIREFOX]]) {
    let browser;
    if(select&&select!==name) {index+=2;continue;}
    try {browser=await type.launch({...(path?{executablePath:path}:{}),timeout:90000,
          ...(name==='chromium'?{args:['--disable-dev-shm-usage','--disable-gpu']}: {})});}
    catch(e){results.push({engine:name,status:'FAIL',error:String(e)});index+=2;continue;}
    try {for(const width of [1440,390]) {
      const id=fixture.article_ids[index++];
      try {const result=await check(browser,name,width,fixture,id);results.push(result);console.log(JSON.stringify(result));}
      catch(e){results.push({engine:name,viewport:width,status:'FAIL',error:String(e)});console.error(name,width,e);}
      fs.writeFileSync(proof('acceptance-results'+(select?'-'+select:'')+'.json'),JSON.stringify(results,null,2));
    }} finally {await browser.close();}
  }
  fs.writeFileSync(proof('acceptance-results'+(select?'-'+select:'')+'.json'),JSON.stringify(results,null,2));
  if(results.some(r=>r.status!=='PASS')) process.exitCode=1;
})().catch(error=>{console.error(error);process.exitCode=1;});
