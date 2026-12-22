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

    function injectStyles() {
        if (document.getElementById('research-suggestion-styles')) return;
        const style = document.createElement('style');
        style.id = 'research-suggestion-styles';
        style.textContent = `
            .research-suggestions { margin: 0 0 1rem; border: 1px solid var(--border-color, #d8dee9); border-radius: 12px; padding: 14px; background: rgba(255,255,255,.55); }
            .research-suggestions__head { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; margin-bottom:10px; }
            .research-suggestions__head h3 { margin:0; font-size:1rem; }
            .research-suggestions__head p { margin:.25rem 0 0; font-size:.86rem; opacity:.75; }
            .research-suggestions__state { font-size:.82rem; white-space:nowrap; opacity:.75; }
            .research-suggestions__list { display:grid; gap:10px; }
            .research-suggestion { border:1px solid var(--border-color, #d8dee9); border-radius:10px; padding:10px 12px; background:var(--surface, #fff); }
            .research-suggestion__top { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
            .research-suggestion__kind { font-weight:700; }
            .research-suggestion__confidence { font-size:.76rem; padding:2px 7px; border-radius:999px; background:#eef3f8; }
            .research-suggestion__source { font-size:.74rem; opacity:.65; }
            .research-suggestion__evidence { margin:8px 0; padding-left:10px; border-left:3px solid #d7a447; font-size:.88rem; line-height:1.45; }
            .research-suggestion__actions { display:flex; flex-wrap:wrap; gap:7px; }
            .research-suggestion__actions button { min-height:32px; }
            .research-suggestion.is-applied { opacity:.7; }
            .research-suggestion.is-applied .research-suggestion__kind::after { content:' · подставлено'; font-weight:400; }
            .history-form { display:grid; gap:8px; margin:8px 0; min-width:0; overflow-wrap:anywhere; }
            .history-form label { display:grid; gap:3px; min-width:0; }
            .history-form input,.history-form select,.history-form textarea { width:100%; min-width:0; box-sizing:border-box; }
            .history-form details { border:1px solid var(--border-color,#d8dee9); padding:8px; border-radius:8px; }
            .history-form summary { cursor:pointer; font-weight:600; }
            .research-suggestions__empty { margin:0; opacity:.7; font-size:.9rem; }
        `;
        document.head.appendChild(style);
    }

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
        return {normalized: normalized.trim(), map};
    }

    document.addEventListener('DOMContentLoaded', () => {
        const form = document.getElementById('article-editor-form');
        const researchPanel = document.querySelector('[data-article-panel="research"]');
        const editorContainer = document.getElementById('article-content-editor');
        const endpoint = document.querySelector('meta[name="research-suggestions-url"]')?.content;
        if (!form || !researchPanel || !editorContainer || !endpoint || typeof Quill === 'undefined') return;

        injectStyles();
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
        queueControls.style.flexWrap='wrap';
        queueControls.innerHTML = '<label>Состояние <select aria-label="Состояние вопросов"><option value="all">Все нерешённые</option><option value="pending">Ожидают</option><option value="deferred">Отложенные</option><option value="resolved">Рассмотренные</option></select></label><span class="research-suggestions__state" aria-live="polite"></span><button type="button" class="btn btn-sm btn-outline" hidden>Показать ещё</button>';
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
            if(item.suggestion_type==='assertion')return 'Историческое утверждение: '+(assertionLabels[item.target_key]||item.target_key);
            if (item.suggestion_type === 'profile') return PROFILE_LABELS[item.target_key] || 'Поле паспорта';
            if (item.suggestion_type === 'relation') {
                const relation = RELATION_LABELS[item.target_key] || 'Историческая связь';
                return `${relation}: ${item.payload?.target_name || 'сущность'}`;
            }
            if (item.suggestion_type === 'citation') return 'Старая ссылка: проверьте источник';
            return EVENT_LABELS[item.target_key] || 'Историческое событие';
        }

        async function showEvidence(item) {
            const evidence=typeof item==='string'?item:item.evidence_text;
            try {
                let block=null,occurrence=0;
                if(item.id){
                    const data=await postMode({mode:'locate',question_id:item.id,content:quill.root.innerHTML});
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
                setTimeout(()=>{quill.focus();quill.setSelection(left,right-left,'silent');},30);
            }catch(error){window.alert(error.message);}
        }
        async function postMode(data){
            const r=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':csrf},
                credentials:'same-origin',body:JSON.stringify({article_id:articleId,...data})});
            const j=await r.json();if(!r.ok)throw Error(j.error||'Операция недоступна');return j;
        }
        async function getMode(data){
            const r=await fetch(endpoint+'?'+new URLSearchParams({article_id:articleId,...data}),{credentials:'same-origin'});
            const j=await r.json();if(!r.ok)throw Error(j.error||'Операция недоступна');return j;
        }
        function elem(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;}
        function field(form,label,tag='input',type='text'){
            const l=elem('label',label),input=elem(tag);input.setAttribute('aria-label',label);if(tag==='input')input.type=type;l.append(input);form.append(l);return input;
        }
        function options(select,values){select.replaceChildren();for(const [v,label] of values){const opt=elem('option',label);opt.value=v;select.append(opt);}return select;}
        function button(label,fn){const b=elem('button',label,'btn btn-sm btn-outline');b.type='button';b.addEventListener('click',fn);return b;}
        function catalog(form,label,kind,extra=()=>({})){
            const q=field(form,label+' (поиск)'),select=field(form,label,'select');
            let serial=0;
            const load=async()=>{const current=++serial;try{const data=await getMode({mode:'choices',kind,q:q.value,...extra()});
                if(current===serial)options(select,[['','Выберите'],...data.choices.map(x=>[x.id,x.label])]);}catch(e){if(current===serial)window.alert(e.message);}};
            form.append(button('Найти',load));const owner=form.closest('details');if(!owner||owner.open)load();else owner.addEventListener('toggle',()=>{if(owner.open&&select.options.length===0)load();});return select;
        }
        const assertionLabels={name:'Имя',birth_date:'Дата рождения',birth_place:'Место рождения',death_date:'Дата смерти',death_place:'Место смерти',education:'Образование',church_rank:'Сан',ordination:'Рукоположение',appointment:'Назначение',transfer:'Перевод',retirement:'Покой',service:'Служение',award:'Награда',kinship:'Родство',marriage:'Брак',origin:'Происхождение',family:'Семья',construction:'Строительство',consecration:'Освящение',closure:'Закрытие',destruction:'Утрата',parish:'Приход',deanery:'Благочиние',other:'Другое'};
        const statusLabels={unreviewed:'Не оценено',confirmed:'Подтверждено',tentative:'Предположительно',disputed:'Спорно',refuted:'Опровергнуто'};
        const actionLabels={accept:'Принято',alternative:'Выбрана альтернатива',custom:'Собственный вариант',add_evidence:'Добавлено доказательство',keep_conflict:'Сохранено противоречие',reject:'Отклонено',defer:'Отложено',reopen:'Возобновлено',new_evidence:'Новые доказательства'};
        const drafts=new Map();
        function dateFields(form){
            const kind=options(field(form,'Вид значения','select'),[['text','Текст'],['date','Дата'],['entity','Сущность'],['event','Событие'],['relation','Отношение']]);
            const text=field(form,'Значение / описание','textarea');const dates=elem('div',undefined,'history-form');form.append(dates);const qualifier=options(field(dates,'Точность даты','select'),[['exact','Точная / неполная'],['circa','Около'],['before','До'],['after','После'],['between','Интервал'],['unknown','Неизвестно']]);
            const date={};for(const [k,l] of [['start_year','Год'],['start_month','Месяц'],['start_day','День'],['end_year','Конец: год'],['end_month','Конец: месяц'],['end_day','Конец: день']])date[k]=field(dates,l,'input','number');
            const style=options(field(dates,'Календарь','select'),[['','Не указан'],['julian','Юлианский'],['gregorian','Григорианский'],['unknown','Неизвестный']]),original=field(dates,'Исходная запись даты');
            let ref=null;const refs=elem('div',undefined,'history-form');form.append(refs);
            const visibility=()=>{dates.style.display=kind.value==='date'?'':'none';text.parentElement.style.display=kind.value==='date'?'none':'';refs.replaceChildren();if(['entity','event','relation'].includes(kind.value))ref=catalog(refs,'Связанный объект',kind.value);};kind.addEventListener('change',visibility);visibility();
            return ()=>kind.value==='date'?{value_kind:'date',date:{date_qualifier:qualifier.value,calendar_style:style.value||null,date_original:original.value||null,...Object.fromEntries(Object.entries(date).map(([k,v])=>[k,v.value===''?null:Number(v.value)]))}}:
                {value_kind:kind.value,value_text:text.value,...(['entity','event','relation'].includes(kind.value)?{reference_id:Number(ref?.value)}:{})};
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
        function valueLabel(a){if(a.value_kind!=='date')return a.value_text||'Вариант';const part=(prefix)=>[a[prefix+'_year'],a[prefix+'_month'],a[prefix+'_day']].filter(v=>v!=null).join('.');return a.date_original||part('start')+(a.end_year!=null?' — '+part('end'):'')||'Дата неизвестна';}
        function questionForm(item,card){
            const details=elem('details',undefined,'history-form');details.append(elem('summary','Разрешить вопрос'));
            const alternatives=(item.payload?.alternatives||[]).filter(a=>!a.restricted);
            for(const a of alternatives){const block=elem('article',undefined,'research-suggestion');block.append(elem('strong',valueLabel(a)+' · '+(statusLabels[a.status]||'Не оценено')+(a.is_primary?' · основной':'')+(a.is_public?' · публичный':'')));
                for(const e of a.evidence||[])if(!e.restricted)block.append(elem('p',[e.source_title,e.locator,e.archive_code,e.quote,e.note].filter(Boolean).join(' · ')||'Историческое доказательство'));details.append(block);}
            const actions=options(field(details,'Решение','select'),item.status==='accepted'||item.status==='rejected'?[['reopen','Пересмотреть']]:
                item.suggestion_type==='assertion'?[['accept','Выбрать вариант'],['custom','Собственный вариант'],['add_evidence','Добавить доказательство'],['keep_conflict','Сохранить противоречие'],['reject','Отклонить'],['defer','Отложить']]:
                [['accept','Выбрать источник'],['reject','Отклонить'],['defer','Отложить']]);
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
            actions.addEventListener('change',configure);details.addEventListener('toggle',()=>{if(details.open&&!extra.dataset.ready){extra.dataset.ready='1';configure();}});
            const feedback=elem('p','');feedback.setAttribute('role','status');
            details.append(button('Сохранить решение',async()=>{if(!reason.value.trim()){feedback.textContent='Укажите основание';return;}
                try{const r=await fetch(endpoint+'/'+item.id,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':csrf},credentials:'same-origin',body:JSON.stringify({action:actions.value,expected_version:item.version,reason:reason.value,detail:build()})});
                    const j=await r.json();if(!r.ok)throw Error(j.error);drafts.delete(item.id);await loadPersisted(false);await loadGroups();}
                catch(e){feedback.textContent=e.message;}}));
            if(item.suggestion_type==='assertion')details.append(button('Обновить вопрос',async()=>{try{await postMode({mode:'refresh_question',question_id:item.id});await loadPersisted(false);}catch(e){feedback.textContent=e.message;}}));
            details.append(feedback);
            if(item.decision_history?.length){const history=elem('details');history.append(elem('summary','История решений'));for(const d of item.decision_history)history.append(elem('p',[d.actor_name,d.at,actionLabels[d.action]||d.action,d.reason].filter(Boolean).join(' · ')));details.append(history);}
            card.append(details);
        }
        const groupBox=elem('section',undefined,'research-suggestion history-form');box.before(groupBox);
        let selectedEntity=null;
        const groupDrafts={};
        async function loadGroups(){
            if(!articleId)return;try{
                const state=await getMode({mode:'historical',...(selectedEntity?{entity_id:selectedEntity}:{})});
                selectedEntity=state.entity_id;groupBox.replaceChildren(elem('h3','Исторические утверждения'));
                const chooser=catalog(groupBox,'Историческая сущность','editable_entity');
                groupBox.append(button('Открыть сущность',()=>{selectedEntity=Number(chooser.value);loadGroups();}));
                const newEntity=elem('details',undefined,'history-form');newEntity.append(elem('summary','Создать сущность для статьи'));
                const entityKind=options(field(newEntity,'Вид','select'),[['person','Персона'],['church','Храм'],['place','Место']]);
                const entityName=field(newEntity,'Историческое имя');newEntity.append(button('Создать сущность',()=>groupCommand({operation:'entity',kind:entityKind.value,name:entityName.value})));groupBox.append(newEntity);
                if(!selectedEntity)return;
                const create=elem('details',undefined,'history-form');create.append(elem('summary','Новая группа утверждений'));
                const type=options(field(create,'Тип','select'),state.types.map(x=>[x,assertionLabels[x]||x]));
                const fact=field(create,'Название факта');create.append(button('Создать группу',()=>groupCommand({operation:'group',entity_id:selectedEntity,assertion_type:type.value,fact_key:fact.value})));groupBox.append(create);
                for(const g of state.groups){const panel=elem('details',undefined,'history-form');panel.append(elem('summary',g.fact_key));
                    const cmd=(data)=>groupCommand({group_id:g.id,expected_version:g.editor_version,...data});
                    const add=elem('details',undefined,'history-form');add.append(elem('summary','Добавить вариант'));const value=dateFields(add);add.append(button('Добавить вариант',()=>cmd({operation:'variant',value:value()})));panel.append(add);
                    for(const a of g.assertions){const alt=elem('details',undefined,'history-form');alt.append(elem('summary',valueLabel(a)+' · '+(statusLabels[a.status]||a.status)+(a.is_primary?' · основной':'')));
                        const status=options(field(alt,'Научный статус','select'),state.statuses.map(x=>[x,statusLabels[x]||x]));status.value=a.status;
                        const primary=field(alt,'Основной вариант','input','checkbox');primary.checked=a.is_primary;
                        const pub=field(alt,'Разрешить публичное отображение','input','checkbox');pub.checked=a.is_public;
                        const reason=field(alt,'Аргументация','textarea');reason.value=groupDrafts[a.id]||'';reason.addEventListener('input',()=>groupDrafts[a.id]=reason.value);
                        const selected=[];for(const e of a.evidence){const check=field(alt,[e.source,e.locator,e.archive_code,e.quote,e.note,e.provenance].filter(Boolean).join(' · ')||'Доказательство','input','checkbox');selected.push([check,e.id]);}
                        alt.append(button('Сохранить оценку',()=>cmd({operation:'review',assertion_id:a.id,status:status.value,primary:primary.checked,public:pub.checked,reason:reason.value,evidence_ids:selected.filter(x=>x[0].checked).map(x=>x[1])})));
                        const evidence=elem('details',undefined,'history-form');evidence.append(elem('summary','Добавить доказательство'));const value=evidenceFields(evidence);evidence.append(button('Добавить доказательство',()=>cmd({operation:'evidence',assertion_id:a.id,evidence:value()})));alt.append(evidence);
                        const history=elem('details');history.append(elem('summary','История решений'));for(const d of a.decisions){
                            const record=elem('div',undefined,'research-suggestion');
                            record.append(elem('p',[d.editor_name,d.created_at,d.argument].filter(Boolean).join(' · ')));
                            record.append(elem('p',`${statusLabels[d.previous_status]||'—'} → ${statusLabels[d.new_status]||'—'} · основной: ${d.previous_primary?'да':'нет'} → ${d.new_primary?'да':'нет'} · публичность: ${d.previous_public?'да':'нет'} → ${d.new_public?'да':'нет'}`));
                            if(d.transition_context?.role)record.append(elem('p',d.transition_context.role==='selected_primary'?'Выбран основным':'Снят основной признак'));
                            for(const e of d.evidence_snapshot||[])if(!e.restricted)record.append(elem('p',[e.locator,e.archive_code,e.quote,e.note].filter(Boolean).join(' · ')));
                            history.append(record);
                        }alt.append(history);panel.append(alt);
                    }
                    if(g.assertions.length>1){const links=elem('details',undefined,'history-form');links.append(elem('summary','Связь вариантов'));
                        const labels={alternative:'Альтернатива',contradiction:'Противоречие',variant:'Вариант',compatible:'Совместимо'};
                        for(const link of g.links||[]){const l=g.assertions.find(a=>a.id===link.left_id),r=g.assertions.find(a=>a.id===link.right_id);if(l&&r)links.append(elem('p',[valueLabel(l),labels[link.kind],valueLabel(r),link.note].filter(Boolean).join(' · ')));}
                        const values=g.assertions.map(a=>[a.id,valueLabel(a)]),left=options(field(links,'Первый вариант','select'),values),right=options(field(links,'Второй вариант','select'),values),kind=options(field(links,'Характер связи','select'),state.link_kinds.map(x=>[x,({alternative:'Альтернатива',contradiction:'Противоречие',variant:'Вариант',compatible:'Совместимо'})[x]||x]));
                        const note=field(links,'Пояснение');links.append(button('Связать варианты',()=>cmd({operation:'link',left_id:Number(left.value),right_id:Number(right.value),kind:kind.value,note:note.value})));panel.append(links);}
                    groupBox.append(panel);
                }
            }catch(e){groupBox.append(elem('p',e.message));}
        }
        async function groupCommand(data){try{const result=await postMode({mode:'historical',...data});selectedEntity=result.entity_id;await loadGroups();await loadPersisted(false);}
            catch(e){window.alert(e.message);await loadGroups();}}

        async function review(item, action, card) {
            if (!item.id) return;
            const response = await fetch(`${endpoint}/${item.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                credentials: 'same-origin',
                body: JSON.stringify({action, expected_version: item.version,
                    reason: action === 'reopen' ? 'Возвращено к рассмотрению редактором' : undefined})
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
            if(!preservePersisted)list.replaceChildren();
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
                card.querySelector('.research-suggestion__confidence').textContent = item.suggestion_type==='assertion'?'Историческое утверждение':`${item.confidence || 0}%`;
                card.querySelector('.research-suggestion__source').textContent = sourceLabel;
                card.querySelector('.research-suggestion__evidence').textContent = item.evidence_text || '';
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
                actions.appendChild(locate);

                if (item.status === 'deferred') {
                    const reopen = document.createElement('button');
                    reopen.type = 'button'; reopen.className = 'btn btn-sm btn-outline';
                    reopen.textContent = 'Вернуть к рассмотрению';
                    reopen.addEventListener('click', async () => {
                        reopen.disabled = true;
                        try { await review(item,'reopen',card); }
                        catch(error) { reopen.disabled=false; window.alert(error.message); }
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
                        catch (error) { accept.disabled = false; window.alert(error.message); }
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
                        catch (error) { accept.disabled = false; window.alert(error.message); }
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

                if (item.id && !['accepted','rejected'].includes(item.status)) {
                    const reject = document.createElement('button');
                    reject.type = 'button';
                    reject.className = 'btn btn-sm btn-outline';
                    reject.textContent = 'Не использовать';
                    reject.addEventListener('click', async () => {
                        reject.disabled = true;
                        try { await review(item, 'reject', card); }
                        catch (error) { reject.disabled = false; window.alert(error.message); }
                    });
                    actions.appendChild(reject);
                }
                if(item.id&&['assertion','citation'].includes(item.suggestion_type))questionForm(item,card);
                desired.push(card);
            });
            const keep=new Set(desired);
            for(const card of [...list.children])if(!keep.has(card))card.remove();
            desired.forEach((card,index)=>{if(list.children[index]!==card)list.insertBefore(card,list.children[index]||null);});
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
                render();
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

        quill.on('text-change', scheduleAnalysis);
        profileKind?.addEventListener('change', scheduleAnalysis);
        loadPersisted();
        loadGroups();
        if(new URLSearchParams(location.search).has('research')) document.querySelector('[data-article-tab="research"]')?.click();
        scheduleAnalysis();
    });
})();