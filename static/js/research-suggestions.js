(() => {
    'use strict';

    const EVENT_LABELS = {
        birth: 'Рождение', death: 'Смерть', ordination: 'Рукоположение',
        appointment: 'Назначение', service: 'Служение', founded: 'Основание',
        consecrated: 'Освящение', closed: 'Закрытие', destroyed: 'Утрата',
        restored: 'Восстановление', other: 'Событие'
    };
    const PROFILE_LABELS = {
        birth_date: 'Дата рождения', death_date: 'Дата смерти',
        founded_year: 'Год основания', closed_year: 'Год закрытия / утраты'
    };
    const RELATION_LABELS = {
        served_at: 'Служил в', associated_with: 'Связан с', relative: 'Родственник',
        dedicated_to: 'Посвящён', located_in: 'Находится в', mentioned_with: 'Упоминается вместе'
    };

    function articleIdFromPath() {
        const match = window.location.pathname.match(/\/article\/(\d+)\/edit\/?$/);
        return match ? Number.parseInt(match[1], 10) : null;
    }

    function normalizedWithMap(text) {
        let normalized = '';
        const map = [];
        let previousWhitespace = false;
        for (let i = 0; i < text.length; i += 1) {
            const char = text[i];
            if (/\s/.test(char)) {
                if (!previousWhitespace) {
                    normalized += ' ';
                    map.push(i);
                }
                previousWhitespace = true;
            } else {
                normalized += char;
                map.push(i);
                previousWhitespace = false;
            }
        }
        const leading=normalized.length-normalized.trimStart().length;
        return {normalized: normalized.trim(), map:map.slice(leading,leading+normalized.trim().length)};
    }

    document.addEventListener('DOMContentLoaded', () => {
        const form = document.getElementById('article-editor-form');
        const researchPanel = document.querySelector('[data-article-panel="research"]');
        const editorContainer = document.getElementById('article-content-editor');
        const endpoint = document.querySelector('meta[name="research-suggestions-url"]')?.content;
        if (!form || !researchPanel || !editorContainer || !endpoint || typeof Quill === 'undefined') return;

        const quill = Quill.find(editorContainer);
        if (!quill) return;

        const articleId = articleIdFromPath();
        const profileKind = document.getElementById('profile-kind');
        const heading = researchPanel.querySelector('.article-sidebar__heading');
        const box = document.createElement('section');
        box.className = 'research-suggestions';
        box.setAttribute('aria-live', 'polite');
        box.innerHTML = `
            <div class="research-suggestions__head">
                <div><h3><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Распознано в тексте</h3>
                <p>Система предлагает исторические данные и связи, но ничего не делает фактом без вашей проверки.</p></div>
                <span class="research-suggestions__state">Ожидание текста</span>
            </div>
            <div class="research-suggestions__list"><p class="research-suggestions__empty">Предложений пока нет.</p></div>`;
        if (heading?.nextSibling) researchPanel.insertBefore(box, heading.nextSibling);
        else researchPanel.prepend(box);

        const list = box.querySelector('.research-suggestions__list');
        const state = box.querySelector('.research-suggestions__state');
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
        let persisted = [];
        let live = [];
        let timer = null;
        let requestSerial = 0;
        let queueSerial = 0;
        let nextAfterId = null;
        let queueTotal = 0;
        let queueToken = null;
        const queueControls = document.createElement('div');
        queueControls.className = 'research-suggestions__head';
        queueControls.classList.add('research-suggestions__queue');
        queueControls.innerHTML = '<label class="history-field"><span class="form__label">Состояние</span><select class="form__select" aria-label="Состояние вопросов"><option value="all">Все нерешённые</option><option value="pending">Ожидают</option><option value="deferred">Отложенные</option><option value="resolved">Рассмотренные</option></select></label><span class="research-suggestions__state" aria-live="polite"></span><button type="button" class="btn btn-sm btn-outline" hidden>Показать ещё</button>';
        list.after(queueControls);
        const queueFilter = queueControls.querySelector('select');
        const queueCount = queueControls.querySelector('span');
        const queueMore = queueControls.querySelector('button');
        queueControls.hidden = !articleId;
        queueFilter.addEventListener('change', () => loadPersisted(false));
        queueMore.addEventListener('click', () => loadPersisted(false,true));

        function renderQueueControls() {
            queueCount.textContent = `В архиве: ${queueTotal}; показано: ${persisted.length}`;
            queueMore.hidden = nextAfterId === null;
            queueMore.style.display=nextAfterId === null ? 'none' : '';
        }

        function mergedSuggestions() {
            const byFingerprint = new Map();
            (['deferred','resolved'].includes(queueFilter.value) ? persisted : [...persisted, ...live]).forEach(item => {
                const key = item.fingerprint || `${item.suggestion_type}:${item.target_key}:${item.evidence_text}`;
                const existing = byFingerprint.get(key);
                if (!existing || (!existing.id && item.id)) byFingerprint.set(key, item);
            });
            return [...byFingerprint.values()].sort((a, b) => (b.confidence || 0) - (a.confidence || 0));
        }

        function labelFor(item) {
            if(item.suggestion_type==='correction')return 'Предложение исследователя';
            if(item.suggestion_type==='ocr_entity')return 'Закрытый OCR-кандидат: '+(item.payload?.candidate_name||'сущность');
            if(item.suggestion_type==='assertion')return 'Историческое утверждение: '+(assertionLabels[item.target_key]||item.target_key);
            if (item.suggestion_type === 'profile') return PROFILE_LABELS[item.target_key] || 'Поле паспорта';
            if (item.suggestion_type === 'relation') {
                const relation = RELATION_LABELS[item.target_key] || 'Историческая связь';
                return `${relation}: ${item.payload?.target_name || 'сущность'}`;
            }
            if (item.suggestion_type === 'citation') return 'Старая ссылка: проверьте источник';
            return EVENT_LABELS[item.target_key] || 'Историческое событие';
        }

        let locateSerial=0,locateRevision=0;
        function notify(message,host=box){let p=host.querySelector(':scope > [data-history-notice]');if(!p){p=elem('p','','research-suggestion__evidence');p.dataset.historyNotice='1';p.setAttribute('role','status');p.setAttribute('tabindex','-1');host.prepend(p);}p.textContent=message;}
        async function showEvidence(item) {
            const serial=++locateSerial,html=quill.root.innerHTML;
            const revision=locateRevision;
            const current=()=>serial===locateSerial&&revision===locateRevision&&html===quill.root.innerHTML;
            const evidence=typeof item==='string'?item:item.evidence_text;
            try {
                let block=null,occurrence=0;
                if(item.id){
                    const data=await postMode({mode:'locate',question_id:item.id,content:html});
                    if(!current())throw Error('Текст изменился; повторите поиск фрагмента');
                    const names='p,li,blockquote,h1,h2,h3,h4,h5,h6,td,th,pre,div';
                    const blocks=[...quill.root.querySelectorAll(names)].filter(n=>!n.querySelector(names));
                    block=blocks[data.location.block_hint];occurrence=data.location.occurrence_in_block;
                    if(!block)throw Error('Место не найдено в редакторе');
                }
                let base=0,text='',indices=[];
                if(block){
                    const blot=Quill.find(block);
                    if(!blot)throw Error('Место нельзя однозначно выделить');
                    base=quill.getIndex(blot);
                    const length=blot.length();
                    const delta=quill.getContents(base,length);
                    let pos=base;
                    for(const {insert} of delta.ops){if(typeof insert==='string'){
                        text+=insert;for(let i=0;i<insert.length;i++)indices.push(pos++);
                    }else pos++;}
                }else {
                    let pos=0;for(const {insert} of quill.getContents().ops){if(typeof insert==='string'){
                        text+=insert;for(let i=0;i<insert.length;i++)indices.push(pos++);
                    }else pos++;}
                }
                const hay=normalizedWithMap(text),needle=normalizedWithMap(evidence||'').normalized;
                const hits=[];let start=0,hit;
                if(!needle)throw Error('Фрагмент недоступен');
                while((hit=hay.normalized.indexOf(needle,start))>=0){hits.push(hit);start=hit+needle.length;}
                if(!block&&hits.length!==1)throw Error('Несколько совпадений; выберите место вручную');
                const index=hits[occurrence];
                if(index===undefined)throw Error('Контекст изменился; проверьте текст самостоятельно');
                const left=indices[hay.map[index]],right=indices[hay.map[index+needle.length-1]]+1;
                document.querySelector('[data-article-tab="content"]')?.click();
                setTimeout(()=>{if(!current()){if(serial===locateSerial)notify('Текст изменился; повторите поиск фрагмента');return;}quill.focus();if(current())quill.setSelection(left,right-left,'silent');},30);
            }catch(error){if(serial===locateSerial)notify(error.message);}
        }
        async function postMode(data){
            const r=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':csrf},
                credentials:'same-origin',body:JSON.stringify({article_id:articleId,...data})});
            const j=await r.json();if(!r.ok)throw Object.assign(Error(j.error||'Операция недоступна'),{status:r.status});return j;
        }
        async function getMode(data,signal){
            const r=await fetch(endpoint+'?'+new URLSearchParams({article_id:articleId,...data}),{credentials:'same-origin',signal});
            const j=await r.json();if(!r.ok)throw Error(j.error||'Операция недоступна');return j;
        }
        function elem(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;}
        function field(form,label,tag='input',type='text'){
            const checkbox=tag==='input'&&type==='checkbox';
            const l=elem('label',undefined,checkbox?'history-field history-field--check form__group--checkbox':'history-field'+(tag==='textarea'?' history-field--wide':''));
            const input=elem(tag,undefined,checkbox?'':tag==='select'?'form__select':'form__input');
            const caption=elem('span',label,checkbox?'':'form__label');
            input.setAttribute('aria-label',label);
            if(tag==='input')input.type=type;
            if(tag==='textarea')input.rows=2;
            if(tag==='select')input.addEventListener('change',()=>{if(!input.selectedOptions[0]?.disabled)delete input.dataset.unavailable;});
            l.append(...(checkbox?[input,caption]:[caption,input]));form.append(l);return input;
        }
        // Явная сетка содержимого сохраняет нативный summary и порядок фокуса
        // даже в браузерах, где details сам не раскладывает внутренние поля по grid.
        function layoutDetails(root){
            for(const details of root.querySelectorAll('details.history-form')){
                if(details.querySelector(':scope > .history-form__body'))continue;
                const body=elem('div',undefined,'history-form history-form__body');
                body.append(...[...details.children].filter(child=>child.tagName!=='SUMMARY'));
                details.append(body);
            }
        }
        function options(select,values){select.replaceChildren();for(const [v,label] of values){const opt=elem('option',label);opt.value=v;select.append(opt);}return select;}
        function button(label,fn){const b=elem('button',label,'btn btn-sm btn-outline');b.type='button';b.addEventListener('click',fn);return b;}
        function catalog(form,label,kind,extra=()=>({}),action=null){
            const row=elem('div',undefined,'history-catalog'+(action?' history-catalog--action':''));form.append(row);
            const q=field(row,label+' (поиск)'),select=field(row,label,'select');
            const feedback=elem('p','','research-suggestion__state');feedback.setAttribute('role','status');
            let serial=0,controller=null,next=null,selected=null;
            options(select,[['','Выберите']]);
            const load=async(page=1,selectedId=select.value)=>{
                const current=++serial;controller?.abort();controller=new AbortController();
                feedback.textContent='Загрузка…';more.disabled=true;
                try{
                    const data=await getMode({mode:'choices',kind,q:q.value,page,...extra(),...(selectedId?{selected_id:selectedId}:{})},controller.signal);
                    if(current!==serial)return;
                    if(select.value&&select.value!==String(selectedId||'')&&!select.dataset.restoringChoice){await load(1,select.value);return;}
                    selected=data.selected;
                    const rows=new Map(page>1?[...select.options].filter(o=>o.value).map(o=>[o.value,o.textContent]):[]);
                    for(const x of data.choices)rows.set(String(x.id),x.label);
                    if(selected)rows.set(String(selected.id),selected.label);
                    options(select,[['','Выберите'],...rows]);
                    if(selected)select.value=String(selected.id);
                    else if(selectedId){const opt=elem('option','Ранее выбранный объект недоступен');opt.value=selectedId;opt.disabled=true;select.append(opt);select.value=selectedId;select.dataset.unavailable='1';}
                    if(selected||!selectedId)delete select.dataset.unavailable;
                    next=data.next_page;feedback.textContent=select.dataset.unavailable?'Выбранный объект удалён или недоступен. Выберите другой.':rows.size?'':'Ничего не найдено';
                }catch(e){if(current===serial&&e.name!=='AbortError')feedback.textContent='Ошибка поиска: '+e.message;}
                finally{if(current===serial){more.disabled=false;more.hidden=!next;more.style.display=next?'':'none';}}
            };
            const search=button('Найти',()=>load()),more=button('Следующие результаты',()=>load(next));more.hidden=true;more.style.display='none';
            q.parentElement.after(search);
            if(action)row.append(button(action.label,()=>action.run(select)));
            row.append(more,feedback);
            select.restoreChoice=async(id)=>{select.dataset.restoringChoice='1';try{await load(1,id);}finally{delete select.dataset.restoringChoice;}};
            select.addEventListener('change',()=>{if(!select.selectedOptions[0]?.disabled)delete select.dataset.unavailable;});
            q.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();load();}});
            const owner=form.closest('details');if(!owner||owner.open)load();else owner.addEventListener('toggle',()=>{if(owner.open&&select.options.length===1&&!owner.dataset.restoring)load();});
            return select;
        }
        // Черновики принадлежат конкретной операции, а не всему редактору статьи.
        const formDrafts=new Map();
        const ownFields=(root)=>[...root.querySelectorAll('input,select,textarea')].filter(e=>e.closest('[data-draft-key]')===root);
        function draftKey(root,key){root.dataset.draftKey=key;root.addEventListener('input',e=>{if(e.target.closest('[data-draft-key]')===root)root.dataset.dirty='1';});root.addEventListener('change',e=>{if(e.target.closest('[data-draft-key]')===root&&!root.dataset.restoring)root.dataset.dirty='1';});return root;}
        function capture(root){for(const node of root.querySelectorAll('[data-draft-key]')){
            if(!node.dataset.dirty)continue;
            formDrafts.set(node.dataset.draftKey,{fields:ownFields(node).map(e=>({label:e.getAttribute('aria-label'),key:e.dataset.draftField,tag:e.tagName,type:e.type,value:e.value,checked:e.type==='checkbox'?e.checked:null})),open:node.open});
        }}
        async function restore(root){for(const node of root.querySelectorAll('[data-draft-key]')){
            const saved=formDrafts.get(node.dataset.draftKey);if(!saved)continue;
            node.dataset.restoring='1';node.inert=true;node.setAttribute('aria-busy','true');
            for(let d=node;d&&d!==root;d=d.parentElement)if(d.tagName==='DETAILS')d.open=true;
            for(const f of saved.fields){
                const e=ownFields(node).find(x=>(f.key?x.dataset.draftField===f.key:x.getAttribute('aria-label')===f.label)&&x.tagName===f.tag&&x.type===f.type);if(!e){if(f.key&&f.checked){node.dataset.unavailable='1';notify('Часть выбранных доказательств недоступна; заново выберите основание.',node);if(!node.querySelector('[data-accept-missing]')){const confirm=button('Подтвердить изменение состава доказательств',()=>{delete node.dataset.unavailable;confirm.remove();});confirm.dataset.acceptMissing='1';node.append(confirm);}}continue;}
                if(e.restoreChoice&&f.value)await e.restoreChoice(f.value);
                else if(f.checked!==null)e.checked=f.checked;
                else if(e.tagName==='SELECT'&&![...e.options].some(o=>o.value===f.value)){const opt=elem('option','Прежний вариант недоступен');opt.value=f.value;opt.disabled=true;e.append(opt);e.value=f.value;e.dataset.unavailable='1';notify('Прежний вариант недоступен; выберите другой.',node);continue;}
                else e.value=f.value;
                e.dispatchEvent(new Event('change'));
            }
            delete node.dataset.restoring;node.inert=false;node.removeAttribute('aria-busy');node.dataset.dirty='1';
        }}
        function forget(node){if(node?.dataset.draftKey){formDrafts.delete(node.dataset.draftKey);delete node.dataset.dirty;}}
        function unavailable(node){return node?.dataset.unavailable||node?.querySelector('[data-unavailable]');}
        const assertionLabels={name:'Имя',birth_date:'Дата рождения',birth_place:'Место рождения',death_date:'Дата смерти',death_place:'Место смерти',education:'Образование',church_rank:'Сан',ordination:'Рукоположение',appointment:'Назначение',transfer:'Перевод',retirement:'Покой',service:'Служение',award:'Награда',kinship:'Родство',marriage:'Брак',origin:'Происхождение',family:'Семья',construction:'Строительство',consecration:'Освящение',closure:'Закрытие',destruction:'Утрата',parish:'Приход',parish_history:'История прихода',jubilee:'Юбилей',church_feast:'Церковная дата (неподвижная)',deanery:'Благочиние',other:'Другое'};
        const statusLabels={unreviewed:'Не оценено',confirmed:'Подтверждено',tentative:'Предположительно',disputed:'Спорно',refuted:'Опровергнуто'};
        const actionLabels={accept:'Принято',alternative:'Выбрана альтернатива',custom:'Собственный вариант',add_evidence:'Добавлено доказательство',keep_conflict:'Сохранено противоречие',reject:'Отклонено',defer:'Отложено',reopen:'Возобновлено',new_evidence:'Новые доказательства',check:'Проверено'};
        const drafts=new Map();
        function dateFields(form){
            const kind=options(field(form,'Вид значения','select'),[['text','Текст'],['date','Дата'],['entity','Сущность'],['event','Событие'],['relation','Отношение']]);
            const text=field(form,'Значение / описание','textarea');const dates=elem('div',undefined,'history-form history-dates');form.append(dates);const qualifier=options(field(dates,'Точность даты','select'),[['exact','Точная / неполная'],['circa','Около'],['before','До'],['after','После'],['between','Интервал'],['unknown','Неизвестно']]);
            const date={};for(const [k,l] of [['start_year','Год'],['start_month','Месяц'],['start_day','День'],['end_year','Конец: год'],['end_month','Конец: месяц'],['end_day','Конец: день']])date[k]=field(dates,l,'input','number');
            const style=options(field(dates,'Календарь','select'),[['','Не указан'],['julian','Юлианский'],['gregorian','Григорианский'],['unknown','Неизвестный']]),original=field(dates,'Исходная запись даты');
            let ref=null;const refs=elem('div',undefined,'history-form');form.append(refs);const provenance=field(form,'Происхождение утверждения','textarea');
            const visibility=()=>{dates.style.display=kind.value==='date'?'':'none';text.parentElement.style.display=kind.value==='date'?'none':'';refs.replaceChildren();if(['entity','event','relation'].includes(kind.value))ref=catalog(refs,'Связанный объект',kind.value);};kind.addEventListener('change',visibility);visibility();
            return ()=>kind.value==='date'?{value_kind:'date',provenance:provenance.value,date:{date_qualifier:qualifier.value,calendar_style:style.value||null,date_original:original.value||null,...Object.fromEntries(Object.entries(date).map(([k,v])=>[k,v.value===''?null:Number(v.value)]))}}:
                {value_kind:kind.value,value_text:text.value,provenance:provenance.value,...(['entity','event','relation'].includes(kind.value)?{reference_id:Number(ref?.value)}:{})};
        }
        function parishFields(form){
            const type=options(field(form,'Вид приходского свидетельства','select'),[
                ['parish_appointment','Назначение'],['parish_service','Служение в конкретную дату'],['parish_service_period','Явно указанный период служения'],
                ['parish_transfer','Перевод'],['parish_construction','Строительство'],['parish_dedication','Посвящение / освящение'],
                ['parish_affiliation','Приписной храм'],['parish_school','Школа'],['parish_population','Численность'],['parish_photo','Фотография']]);
            const title=field(form,'Заголовок свидетельства'),description=field(form,'Сведения из источника','textarea');
            const qualifier=options(field(form,'Точность даты','select'),[['exact','Точная / неполная'],['circa','Около'],['before','До'],['after','После'],['between','Между датами / явный период'],['unknown','Неизвестно']]);
            const dates={};for(const [k,l] of [['start_year','Год'],['start_month','Месяц'],['start_day','День'],['end_year','Конец: год'],['end_month','Конец: месяц'],['end_day','Конец: день']])dates[k]=field(form,l,'input','number');
            const personBox=elem('div',undefined,'history-form'), relatedBox=elem('div',undefined,'history-form');form.append(personBox,relatedBox);
            let person,role,related,relatedRole;
            const configure=()=>{personBox.replaceChildren();relatedBox.replaceChildren();person=role=related=relatedRole=null;
                if(['parish_appointment','parish_service','parish_service_period','parish_transfer'].includes(type.value)){
                    person=catalog(personBox,'Член причта','person');role=options(field(personBox,'Роль в причте','select'),[['rector','Настоятель'],['priest','Священник'],['deacon','Диакон'],['psalmist','Псаломщик'],['clergy','Член причта']]);}
                if(['parish_transfer','parish_affiliation'].includes(type.value)){
                    related=catalog(relatedBox,'Другой храм','church');relatedRole=options(field(relatedBox,'Связь','select'),type.value==='parish_transfer'?[['transfer_from','Из другого храма в этот'],['transfer_to','Из этого храма в другой']]:[['affiliated_church','Приписной к этому храму']]);}
                if(type.value==='parish_service_period')qualifier.value='between';};
            type.addEventListener('change',configure);configure();
            const source=catalog(form,'Источник свидетельства','source'),slot=elem('div',undefined,'history-form');form.append(slot);let citation=null;
            source.addEventListener('change',()=>{slot.replaceChildren();citation=source.value?catalog(slot,'Точная цитата','article_citation',()=>({source_id:source.value})):null;});
            form.append(elem('p','Указывайте период только если обе границы служения явно указаны в источнике. Для фотографии выбирайте точную ссылку на скан. После добавления отдельно оцените вариант и разрешите публичное отображение.'));
            return ()=>({event_type:type.value,title:title.value,description:description.value,date:{date_qualifier:qualifier.value,...Object.fromEntries(Object.entries(dates).map(([k,v])=>[k,v.value===''?null:Number(v.value)]))},
                ...(person?{person_id:Number(person.value),role:role.value}:{}),...(related?{related_church_id:Number(related.value),related_role:relatedRole.value}:{}),article_citation_id:Number(citation?.value)});
        }
        function evidenceFields(form){
            const source=catalog(form,'Источник','source'),kind=options(field(form,'Точная ссылка','select'),[['','Без уточнения'],['article_citation','Цитата статьи'],['event_citation','Цитата события']]);
            const slot=elem('div',undefined,'history-form');form.append(slot);let cite=null;
            kind.addEventListener('change',()=>{slot.replaceChildren();if(kind.value)cite=catalog(slot,'Цитата',kind.value,()=>({source_id:source.value}));});
            source.addEventListener('change',()=>{kind.value='';slot.replaceChildren();cite=null;});
            const character=options(field(form,'Характер','select'),[['supports','Подтверждает'],['refutes','Опровергает'],['indirect','Косвенное'],['context','Контекст']]);
            const locator=field(form,'Страница / лист'),archive=field(form,'Архивный шифр'),quote=field(form,'Цитата','textarea'),note=field(form,'Пояснение','textarea'),provenance=field(form,'Происхождение');
            return ()=>({source_id:Number(source.value),character:character.value,locator:locator.value,archive_code:archive.value,quote:quote.value,note:note.value,provenance:provenance.value,...(kind.value&&cite?.value?{[kind.value+'_id']:Number(cite.value)}:{})});
        }
        function valueLabel(a){return a.value_label||a.value_text||'Значение недоступно';}
        function questionForm(item,card){
            const details=elem('details',undefined,'history-form');details.append(elem('summary','Разрешить вопрос'));
            const alternatives=(item.payload?.alternatives||[]).filter(a=>!a.restricted);
            for(const a of alternatives){const block=elem('article',undefined,'research-suggestion');block.append(elem('strong',valueLabel(a)+' · '+(statusLabels[a.status]||'Не оценено')+(a.is_primary?' · основной':'')+(a.is_public?' · публичный':'')));
                for(const e of a.evidence||[])if(!e.restricted)block.append(elem('p',([e.source_title,e.locator,e.archive_code,e.quote,e.note].filter(Boolean).join(' · ')||'Историческое доказательство')+(e.admissible===false?' · Недоступно для научного решения':'')));details.append(block);}
            const ocr=item.suggestion_type==='ocr_entity';
            const ocrActions={pending:[['accept','Подтвердить кандидата (без записи факта)'],['reject','Отклонить'],['defer','Отложить'],['check','Проверить актуальность']],
                deferred:[['accept','Подтвердить кандидата (без записи факта)'],['reject','Отклонить'],['reopen','Вернуть к рассмотрению'],['check','Проверить актуальность']],
                accepted:[['reopen','Пересмотреть'],['check','Проверить актуальность']],rejected:[['reopen','Пересмотреть']],stale:[['reopen','Пересмотреть при восстановленном контексте'],['check','Проверить актуальность']]};
            const correctionActions={pending:[['accept','Принять к работе (без изменения статьи)'],['reject','Отклонить'],['defer','Отложить']],deferred:[['accept','Принять к работе'],['reject','Отклонить'],['reopen','Вернуть']],accepted:[['reopen','Пересмотреть']],rejected:[['reopen','Пересмотреть']]};
            const actions=options(field(details,'Решение','select'),item.suggestion_type==='correction'?(correctionActions[item.status]||[]):ocr?(ocrActions[item.status]||[]):item.status==='accepted'||item.status==='rejected'?[['reopen','Пересмотреть']]:
                item.suggestion_type==='assertion'?[['accept','Выбрать вариант'],['custom','Собственный вариант'],['add_evidence','Добавить доказательство'],['keep_conflict','Сохранить противоречие'],['reject','Отклонить'],['defer','Отложить']]:
                [['accept','Выбрать источник'],['reject','Отклонить'],['defer','Отложить']]);
            draftKey(details,'question:'+item.id);
            const reason=field(details,'Аргументация','textarea');reason.required=true;reason.value=drafts.get(item.id)||'';
            reason.addEventListener('input',()=>drafts.set(item.id,reason.value));
            const extra=elem('div',undefined,'history-form');details.append(extra);let build=()=>({});
            function configure(){extra.replaceChildren();const op=actions.value;
                if(item.suggestion_type==='assertion'&&['accept','add_evidence'].includes(op)){
                    const sel=options(field(extra,'Вариант','select'),alternatives.map(a=>[a.id,valueLabel(a)]));
                    const e=op==='add_evidence'?evidenceFields(extra):null;build=()=>({assertion_id:Number(sel.value),...(e?{evidence:e()}:{})});
                }else if(op==='custom'){const v=dateFields(extra);build=()=>({value:v()});}
                else if(item.suggestion_type==='citation'&&op==='accept'){
                    const source=catalog(extra,'Источник','source'),kind=options(field(extra,'Уточнить ссылку','select'),[['','Без уточнения'],['article_citation','Цитата статьи'],['event_citation','Цитата события']]);
                    const slot=elem('div',undefined,'history-form');extra.append(slot);let cite=null;
                    kind.addEventListener('change',()=>{slot.replaceChildren();if(kind.value)cite=catalog(slot,'Цитата',kind.value,()=>({source_id:source.value}));});
                    source.addEventListener('change',()=>{kind.value='';slot.replaceChildren();cite=null;});
                    const pages=field(extra,'Страницы / листы'),quote=field(extra,'Цитата','textarea'),note=field(extra,'Примечание','textarea');
                    build=()=>({source_id:Number(source.value),...(pages.value?{pages:pages.value}:{}),...(note.value?{note:note.value}:{}),...(quote.value?{quote:quote.value}:{}),...(kind.value&&cite?.value?{[kind.value+'_id']:Number(cite.value)}:{})});
                }
                else build=()=>({});
            }
            actions.addEventListener('change',()=>{extra.dataset.ready='1';configure();});details.addEventListener('toggle',()=>{if(details.open&&!extra.dataset.ready){extra.dataset.ready='1';configure();}});
            const feedback=elem('p','');feedback.setAttribute('role','status');
            let busy=false;
            const save=button('Сохранить решение',async()=>{if(busy)return;if(unavailable(details)){feedback.textContent='Выберите доступный объект';return;}if(!reason.value.trim()){feedback.textContent='Укажите основание';return;}
                busy=true;save.disabled=true;try{const r=await fetch(endpoint+'/'+item.id,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':csrf},credentials:'same-origin',body:JSON.stringify({action:actions.value,expected_version:item.version,reason:reason.value,detail:build()})});
                    const j=await r.json();if(!r.ok)throw Object.assign(Error(j.error),{status:r.status});drafts.delete(item.id);forget(details);await loadPersisted(false);if(!ocr)await loadGroups();else if(actions.value==='check')notify(j.status==='stale'?'Контекст кандидата устарел; требуется новое предложение или восстановление точной привязки.':'Контекст кандидата актуален.');}
                catch(e){if(e.status===409){capture(list);await loadPersisted(false);const latest=persisted.find(row=>row.id===item.id);notify('Вопрос изменён другим редактором. '+(latest?'Версия '+item.version+' → '+latest.version+'.':'Вопрос недоступен в текущем списке.')+' Проверьте обновлённые варианты и основание; черновик сохранён.');}else feedback.textContent=e.message;}finally{busy=false;save.disabled=false;}});details.append(save);
            if(item.suggestion_type==='assertion')details.append(button('Обновить вопрос',async()=>{try{await postMode({mode:'refresh_question',question_id:item.id});await loadPersisted(false);}catch(e){feedback.textContent=e.message;}}));
            details.append(feedback);
            if(item.decision_history?.length){const history=elem('details');history.append(elem('summary','История решений'));for(const d of item.decision_history){const chosen=d.basis_payload?.alternatives?.find(a=>a.id===d.detail?.chosen_id&&!a.restricted);history.append(elem('p',[d.actor_name,d.at,actionLabels[d.action]||d.action,chosen&&valueLabel(chosen),d.reason].filter(Boolean).join(' · ')));}details.append(history);}
            card.append(details);layoutDetails(card);
        }
        const groupBox=elem('section',undefined,'research-suggestion history-form');box.before(groupBox);
        let selectedEntity=null,groupSerial=0,lastGroups=[];
        const groupDrafts={};
        async function loadGroups(){
            if(!articleId)return;try{
                capture(groupBox);const serial=++groupSerial;const state=await getMode({mode:'historical',...(selectedEntity?{entity_id:selectedEntity}:{})});if(serial!==groupSerial)return;capture(groupBox);const openGroups=new Set([...groupBox.querySelectorAll('details[data-group-key][open]')].map(d=>d.dataset.groupKey));
                lastGroups=state.groups;selectedEntity=state.entity_id;groupBox.replaceChildren(elem('h3','Исторические утверждения'));
                catalog(groupBox,'Историческая сущность','editable_entity',()=>({}),{label:'Открыть сущность',run(chooser){selectedEntity=Number(chooser.value);loadGroups();}});
                const newEntity=draftKey(elem('details',undefined,'history-form'),'new-entity');newEntity.append(elem('summary','Создать сущность для статьи'));
                const entityKind=options(field(newEntity,'Вид','select'),[['person','Персона'],['church','Храм'],['place','Место']]);
                const entityName=field(newEntity,'Историческое имя');newEntity.append(button('Создать сущность',()=>groupCommand({operation:'entity',kind:entityKind.value,name:entityName.value})));groupBox.append(newEntity);
                if(!selectedEntity){layoutDetails(groupBox);await restore(groupBox);return;}
                const create=draftKey(elem('details',undefined,'history-form'),'new-group:'+selectedEntity);create.append(elem('summary','Новая группа утверждений'));
                const type=options(field(create,'Тип','select'),state.types.filter(x=>x!=='parish_history'||state.entity_kind==='church').map(x=>[x,assertionLabels[x]||x]));
                const fact=field(create,'Название факта');create.append(button('Создать группу',()=>groupCommand({operation:'group',entity_id:selectedEntity,assertion_type:type.value,fact_key:fact.value})));groupBox.append(create);
                if(state.entity_kind==='person'){
                    const form=draftKey(elem('details',undefined,'history-form'),'genealogy:'+selectedEntity);
                    form.append(elem('summary','Добавить родственную связь'));
                    form.append(elem('p','Выберите персону и вид связи относительно открытой персоны. Затем добавьте источник, оцените утверждение и разрешите публикацию.'));
                    const relation=options(field(form,'Степень родства','select'),[
                        ['father_of:incoming','Отец'],['mother_of:incoming','Мать'],['parent_of:incoming','Родитель (уточнение неизвестно)'],
                        ['parent_of:outgoing','Ребёнок (родитель)'],['father_of:outgoing','Ребёнок (я — отец)'],['mother_of:outgoing','Ребёнок (я — мать)'],
                        ['spouse_of:outgoing','Супруг(а)'],['sibling_of:outgoing','Брат/сестра'],
                        ['godparent_of:incoming','Восприемник'],['godparent_of:outgoing','Крестник(ца)']]);
                    const target=catalog(form,'Связанная персона','person');
                    form.append(button('Создать вариант связи',()=>{
                        const [relation_type,direction]=relation.value.split(':');
                        return groupCommand({operation:'genealogy',entity_id:selectedEntity,target_id:Number(target.value),relation_type,direction});
                    }));
                    groupBox.append(form);
                }
                for(const g of state.groups){const panel=elem('details',undefined,'history-form');panel.dataset.groupKey=String(g.id);panel.open=openGroups.has(panel.dataset.groupKey);panel.append(elem('summary',g.fact_key));
                    const cmd=(data)=>groupCommand({group_id:g.id,expected_version:g.editor_version,...data});
                    const add=draftKey(elem('details',undefined,'history-form'),'variant:'+g.id);add.append(elem('summary','Добавить вариант'));const parish=g.assertion_type==='parish_history';const value=parish?parishFields(add):dateFields(add);add.append(button('Добавить вариант',()=>cmd(parish?{operation:'parish_variant',event:value()}:{operation:'variant',value:value()})));panel.append(add);
                    for(const a of g.assertions){const alt=draftKey(elem('details',undefined,'history-form'),'review:'+a.id);alt.append(elem('summary',valueLabel(a)+' · '+(statusLabels[a.status]||a.status)+(a.is_primary?' · основной':'')));
                        const status=options(field(alt,'Научный статус','select'),state.statuses.map(x=>[x,statusLabels[x]||x]));status.value=a.status;
                        const primary=field(alt,'Основной вариант','input','checkbox');primary.checked=a.is_primary;
                        const pub=field(alt,'Разрешить публичное отображение','input','checkbox');pub.checked=a.is_public;
                        const reason=field(alt,'Аргументация','textarea');reason.value=groupDrafts[a.id]||'';reason.addEventListener('input',()=>groupDrafts[a.id]=reason.value);
                        const selected=[];for(const e of a.evidence){const label=[e.source,e.locator,e.archive_code,e.quote,e.note,e.provenance].filter(Boolean).join(' · ')||'Доказательство';if(e.admissible===false){alt.append(elem('p',label+' · Недоступно для научного решения'));continue;}const check=field(alt,label,'input','checkbox');check.dataset.draftField='evidence:'+e.id;check.addEventListener('change',()=>delete alt.dataset.unavailable);selected.push([check,e.id]);}
                        alt.append(button('Сохранить оценку',()=>cmd({operation:'review',assertion_id:a.id,status:status.value,primary:primary.checked,public:pub.checked,reason:reason.value,evidence_ids:selected.filter(x=>x[0].checked).map(x=>x[1])})));
                        const evidence=draftKey(elem('details',undefined,'history-form'),'evidence:'+a.id);evidence.append(elem('summary','Добавить доказательство'));const value=evidenceFields(evidence);evidence.append(button('Добавить доказательство',()=>cmd({operation:'evidence',assertion_id:a.id,evidence:value()})));alt.append(evidence);
                        const history=elem('details');history.append(elem('summary','История решений'));for(const d of a.decisions){
                            const record=elem('div',undefined,'research-suggestion');
                            record.append(elem('p',[valueLabel(a),d.editor_name,d.created_at,d.argument].filter(Boolean).join(' · ')));
                            record.append(elem('p',`${statusLabels[d.previous_status]||'—'} → ${statusLabels[d.new_status]||'—'} · основной: ${d.previous_primary?'да':'нет'} → ${d.new_primary?'да':'нет'} · публичность: ${d.previous_public?'да':'нет'} → ${d.new_public?'да':'нет'}`));
                            if(d.transition_context?.role)record.append(elem('p',d.transition_context.role==='selected_primary'?'Выбран основным':'Снят основной признак'));
                            for(const e of d.evidence_snapshot||[])if(!e.restricted)record.append(elem('p',[e.locator,e.archive_code,e.quote,e.note].filter(Boolean).join(' · ')));
                            history.append(record);
                        }alt.append(history);panel.append(alt);
                    }
                    if(g.assertions.length>1){const links=draftKey(elem('details',undefined,'history-form'),'link:'+g.id);links.append(elem('summary','Связь вариантов'));
                        const labels={alternative:'Альтернатива',contradiction:'Противоречие',variant:'Вариант',compatible:'Совместимо'};
                        for(const link of g.links||[]){const l=g.assertions.find(a=>a.id===link.left_id),r=g.assertions.find(a=>a.id===link.right_id);if(l&&r)links.append(elem('p',[valueLabel(l),labels[link.kind],valueLabel(r),link.note].filter(Boolean).join(' · ')));}
                        const values=g.assertions.map(a=>[a.id,valueLabel(a)]),left=options(field(links,'Первый вариант','select'),values),right=options(field(links,'Второй вариант','select'),values),kind=options(field(links,'Характер связи','select'),state.link_kinds.map(x=>[x,({alternative:'Альтернатива',contradiction:'Противоречие',variant:'Вариант',compatible:'Совместимо'})[x]||x]));
                        const note=field(links,'Пояснение');links.append(button('Связать варианты',()=>cmd({operation:'link',left_id:Number(left.value),right_id:Number(right.value),kind:kind.value,note:note.value})));panel.append(links);}
                    groupBox.append(panel);
                }
                layoutDetails(groupBox);await restore(groupBox);
            }catch(e){groupBox.append(elem('p',e.message));}
        }
        let groupBusy=false;
        function groupChanges(before,after){if(!after)return 'Группа недоступна.';if(!before)return 'Версия: '+after.editor_version;const changes=[];const old=new Map(before.assertions.map(a=>[a.id,a]));for(const a of after.assertions){const b=old.get(a.id);if(!b)changes.push('Новый вариант: '+valueLabel(a));else{if(a.status!==b.status||a.is_primary!==b.is_primary||a.is_public!==b.is_public)changes.push(valueLabel(a)+': '+statusLabels[b.status]+' → '+statusLabels[a.status]+', основной '+(a.is_primary?'да':'нет')+', публичный '+(a.is_public?'да':'нет'));if(a.evidence.length!==b.evidence.length)changes.push(valueLabel(a)+': доказательства '+b.evidence.length+' → '+a.evidence.length);old.delete(a.id);}}if(old.size)changes.push('Часть вариантов больше недоступна.');return 'Версия '+before.editor_version+' → '+after.editor_version+'. '+changes.join('; ');}
        async function groupCommand(data){
            if(groupBusy)return;
            const key=({entity:'new-entity',group:'new-group:'+selectedEntity,genealogy:'genealogy:'+selectedEntity,variant:'variant:'+data.group_id,parish_variant:'variant:'+data.group_id,
                review:'review:'+data.assertion_id,evidence:'evidence:'+data.assertion_id,link:'link:'+data.group_id})[data.operation];
            const node=groupBox.querySelector('[data-draft-key="'+key+'"]');
            if(unavailable(node)){notify('Выберите доступный объект',node);return;}
            groupBusy=true;node?.setAttribute('aria-busy','true');
            try{const result=await postMode({mode:'historical',...data});forget(node);if(data.assertion_id)delete groupDrafts[data.assertion_id];selectedEntity=result.entity_id;await loadGroups();await loadPersisted(false);}
            catch(e){if(e.status===409){const before=lastGroups.find(g=>g.id===data.group_id);capture(groupBox);await loadGroups();const after=lastGroups.find(g=>g.id===data.group_id);notify('Другой редактор изменил группу. '+groupChanges(before,after)+' Проверьте актуальные данные. Черновик сохранён; повторите команду явно.',groupBox);}else notify(e.message,groupBox);}
            finally{groupBusy=false;node?.removeAttribute('aria-busy');}
        }

        async function review(item, action, card) {
            if (!item.id) return;
            const response = await fetch(`${endpoint}/${item.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                credentials: 'same-origin',
                body: JSON.stringify({action, expected_version: item.version,
                    reason: item.suggestion_type === 'correction' ? (action === 'accept' ? 'Принято к редакционной работе; статья не изменена' : action === 'reject' ? 'Отклонено редактором' : 'Возвращено к рассмотрению редактором') : action === 'reopen' ? 'Возвращено к рассмотрению редактором' : undefined})
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                if (response.status === 409) await loadPersisted(false);
                throw new Error(data.error || `HTTP ${response.status}`);
            }
            const stillVisible = action === 'reopen' && queueFilter.value !== 'deferred';
            if (stillVisible) {
                persisted = persisted.map(row => row.id === item.id ? {...row,status:data.status,version:data.version} : row);
            } else {
                persisted = persisted.filter(row => row.id !== item.id);
                queueTotal = Math.max(0,queueTotal-1);
            }
            live = live.filter(row => row.fingerprint !== item.fingerprint);
            card?.remove();
            renderQueueControls();
            render();
        }

        function applyProfile(item, card) {
            const fieldName = item.payload?.field;
            const value = item.payload?.value;
            const input = fieldName ? form.querySelector(`[name="${CSS.escape(fieldName)}"]`) : null;
            if (!input || value === undefined || value === null) return;
            input.value = String(value);
            input.dispatchEvent(new Event('input', {bubbles: true}));
            input.dispatchEvent(new Event('change', {bubbles: true}));
            card.classList.add('is-applied');
            const button = card.querySelector('[data-apply-profile]');
            if (button) {
                button.disabled = true;
                button.textContent = 'Подставлено — сохраните статью';
            }
        }

        function render(preservePersisted=false) {
            const items = mergedSuggestions();
            const previous=new Map(preservePersisted?[...list.children].filter(card=>card.dataset.questionId).map(card=>[card.dataset.questionId,card]):[]);
            if(!preservePersisted){capture(list);list.replaceChildren();}
            if (!items.length) {
                list.innerHTML = '<p class="research-suggestions__empty">В текущем тексте не найдено уверенных структурированных фактов.</p>';
                return;
            }
            const desired=[];
            items.forEach(item => {
                // Фоновый анализ не обновляет сохранённые вопросы и не должен закрывать их формы.
                const existing=item.id?previous.get(String(item.id)):null;
                if(existing){desired.push(existing);return;}
                const card = document.createElement('article');
                if(item.id)card.dataset.questionId=String(item.id);
                card.className = 'research-suggestion';
                const sourceLabel = item.id ? 'сохранённое предложение' : 'текущий текст';
                card.innerHTML = `
                    <div class="research-suggestion__top">
                        <span class="research-suggestion__kind"></span>
                        <span class="research-suggestion__confidence"></span>
                        <span class="research-suggestion__source"></span>
                    </div>
                    <div class="research-suggestion__evidence"></div>
                    <div class="research-suggestion__actions"></div>`;
                card.querySelector('.research-suggestion__kind').textContent = labelFor(item);
                card.querySelector('.research-suggestion__confidence').textContent = item.suggestion_type==='correction'?'Ручное дополнение':item.suggestion_type==='assertion'?'Историческое утверждение':item.suggestion_type==='ocr_entity'?('Ручной кандидат · '+({pending:'ожидает',deferred:'отложен',accepted:'рассмотрен',rejected:'отклонён',stale:'устарел'}[item.status]||'')):`${item.confidence || 0}%`;
                card.querySelector('.research-suggestion__source').textContent = sourceLabel;
                card.querySelector('.research-suggestion__evidence').textContent = item.evidence_text || '';
                if (item.suggestion_type === 'correction') {
                    const info=elem('div',undefined,'research-suggestion__evidence');
                    info.append(elem('p','Предлагаемое изменение: '+(item.payload?.proposed_text||'Недоступно')),elem('p','Источник № '+(item.payload?.source_id||'недоступен')+' · '+(item.payload?.locator||'')),elem('p',item.payload?.quote||''),elem('p','Решение касается только предложения, не изменяет статью и не подтверждает факт.'));
                    if(item.payload?.source_id){const link=elem('a','Открыть источник');link.href='/sources/'+Number(item.payload.source_id)+'/';info.append(link);}
                    card.querySelector('.research-suggestion__evidence').after(info);
                }
                if (item.suggestion_type === 'ocr_entity') {
                    const ocr=elem('div',undefined,'research-suggestion__evidence');
                    ocr.append(elem('strong','Закрытая цитата скана (не текст статьи)'),elem('p',item.ocr_quote||'Фрагмент недоступен'));
                    ocr.append(elem('p',[item.payload?.source_title,item.payload?.page_locator,'Скан '+item.payload?.scan_revision,'Проверка '+item.payload?.review_version].filter(Boolean).join(' · ')));
                    if(item.payload?.reason)ocr.append(elem('p','Основание предложения: '+item.payload.reason));
                    if(item.ocr_archive_url){const link=elem('a','Открыть сохранённую версию скана');link.href=item.ocr_archive_url;link.target='_blank';link.rel='noopener';ocr.append(link);}
                    ocr.append(elem('p','Решение относится только к кандидату; исторический факт и публичность не меняются.'));
                    card.querySelector('.research-suggestion__evidence').after(ocr);
                }
                if (item.suggestion_type === 'citation' && item.payload?.origin_urls?.length) {
                    const origins = document.createElement('p');
                    origins.className = 'research-suggestion__source';
                    origins.textContent = 'Исходные адреса: ' + item.payload.origin_urls.join(' · ');
                    card.querySelector('.research-suggestion__evidence').after(origins);
                }
                const actions = card.querySelector('.research-suggestion__actions');

                const locate = document.createElement('button');
                locate.type = 'button';
                locate.className = 'btn btn-sm btn-outline';
                locate.textContent = 'Показать в тексте';
                locate.addEventListener('click', () => showEvidence(item));
                if(item.suggestion_type!=='correction')actions.appendChild(locate);

                if (item.status === 'deferred' && !['ocr_entity','correction'].includes(item.suggestion_type)) {
                    const reopen = document.createElement('button');
                    reopen.type = 'button'; reopen.className = 'btn btn-sm btn-outline';
                    reopen.textContent = 'Вернуть к рассмотрению';
                    reopen.addEventListener('click', async () => {
                        reopen.disabled = true;
                        try { await review(item,'reopen',card); }
                        catch(error) { reopen.disabled=false; notify(error.message); }
                    });
                    actions.appendChild(reopen);
                } else if (item.suggestion_type === 'profile') {
                    const apply = document.createElement('button');
                    apply.type = 'button';
                    apply.className = 'btn btn-sm btn-secondary';
                    apply.dataset.applyProfile = '1';
                    apply.textContent = 'Подставить в поле';
                    apply.addEventListener('click', () => applyProfile(item, card));
                    actions.appendChild(apply);
                } else if (articleId && item.id && item.suggestion_type === 'event') {
                    const accept = document.createElement('button');
                    accept.type = 'button';
                    accept.className = 'btn btn-sm btn-secondary';
                    accept.textContent = 'Принять событие';
                    accept.addEventListener('click', async () => {
                        accept.disabled = true;
                        try { await review(item, 'accept_event', card); }
                        catch (error) { accept.disabled = false; notify(error.message); }
                    });
                    actions.appendChild(accept);
                } else if (articleId && item.id && item.suggestion_type === 'relation') {
                    const accept = document.createElement('button');
                    accept.type = 'button';
                    accept.className = 'btn btn-sm btn-secondary';
                    accept.textContent = 'Принять связь';
                    accept.addEventListener('click', async () => {
                        accept.disabled = true;
                        try { await review(item, 'accept_relation', card); }
                        catch (error) { accept.disabled = false; notify(error.message); }
                    });
                    actions.appendChild(accept);
                } else if (item.suggestion_type === 'event' || item.suggestion_type === 'relation' || item.suggestion_type === 'citation') {
                    const note = document.createElement('span');
                    note.className = 'research-suggestion__source';
                    note.textContent = item.suggestion_type === 'citation'
                        ? 'Добавьте сноску из подтверждённого источника вручную. Исходная ссылка сохранена.'
                        : articleId ? 'Сохраните изменения, затем обновите распознавание.' : 'Сначала создайте статью, затем предложение можно принять.';
                    actions.appendChild(note);
                }

                if (item.id && item.suggestion_type !== 'ocr_entity' && !['accepted','rejected'].includes(item.status)) {
                    const reject = document.createElement('button');
                    reject.type = 'button';
                    reject.className = 'btn btn-sm btn-outline';
                    reject.textContent = 'Не использовать';
                    reject.addEventListener('click', async () => {
                        reject.disabled = true;
                        try { await review(item, 'reject', card); }
                        catch (error) { reject.disabled = false; notify(error.message); }
                    });
                    actions.appendChild(reject);
                }
                if(item.id&&['assertion','citation','ocr_entity','correction'].includes(item.suggestion_type))questionForm(item,card);
                desired.push(card);
            });
            const keep=new Set(desired);
            for(const card of [...list.children])if(!keep.has(card))card.remove();
            desired.forEach((card,index)=>{if(list.children[index]!==card)list.insertBefore(card,list.children[index]||null);});
            if(!preservePersisted)return restore(list);
        }

        async function loadPersisted(refresh=true,append=false) {
            if (!articleId || (append && nextAfterId===null)) return;
            const serial=++queueSerial;
            const query=new URLSearchParams({article_id:articleId,legacy:'0',status:queueFilter.value,limit:'100'});
            if (append) query.set('after_id',String(nextAfterId));
            queueMore.disabled=true;
            try {
                const response=await fetch((refresh ? `${endpoint}/refresh/${articleId}` : endpoint)+'?'+query,
                    refresh ? {method:'POST',headers:{'X-CSRFToken':csrf},credentials:'same-origin'} :
                    {credentials:'same-origin'});
                const data=await response.json();
                if (serial!==queueSerial)return;
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                // Другой редактор мог закрыть элемент уже загруженной страницы.
                // Не смешиваем разные поколения списка и явно перечитываем начало.
                if (append && queueToken!==null && data.queue_token!==queueToken) {
                    await loadPersisted(false,false);
                    return;
                }
                queueToken=data.queue_token ?? null;
                const page=data.suggestions || [];
                const rows=new Map((append ? persisted : []).map(item=>[item.id,item]));
                page.forEach(item=>rows.set(item.id,item));
                persisted=[...rows.values()];
                queueTotal=data.total ?? persisted.length;
                nextAfterId=data.next_after_id ?? null;
                renderQueueControls();
                await render();
            } catch(error) {
                if(serial===queueSerial) state.textContent='Архивные подсказки недоступны';
            } finally {
                if(serial===queueSerial)queueMore.disabled=false;
            }
        }

        async function analyze() {
            const serial = ++requestSerial;
            const html = quill.root.innerHTML;
            if ((quill.getText() || '').trim().length < 20) {
                live = [];
                state.textContent = 'Недостаточно текста';
                render(true);
                return;
            }
            state.textContent = 'Анализируем…';
            try {
                const response = await fetch(endpoint, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        content: html,
                        profile_kind: profileKind?.value || null,
                        article_id: articleId
                    })
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                if (serial !== requestSerial) return;
                live = data.suggestions || [];
                state.textContent = live.length ? `Найдено: ${live.length}` : 'Совпадений нет';
                render(true);
            } catch (error) {
                if (serial !== requestSerial) return;
                state.textContent = 'Анализ временно недоступен';
            }
        }

        function scheduleAnalysis() {
            window.clearTimeout(timer);
            timer = window.setTimeout(analyze, 1100);
        }

        quill.on('text-change',()=>{locateRevision++;scheduleAnalysis();});
        profileKind?.addEventListener('change', scheduleAnalysis);
        loadPersisted();
        loadGroups();
        if(new URLSearchParams(location.search).has('research')) document.querySelector('[data-article-tab="research"]')?.click();
        scheduleAnalysis();
    });
})();