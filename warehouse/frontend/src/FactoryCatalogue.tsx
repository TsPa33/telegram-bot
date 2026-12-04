import {useEffect,useRef,useState} from 'react';
import {Check,ChevronRight,CircleHelp,FileSearch,Folder,Minus,Search} from 'lucide-react';
import {api,type Row} from './api';
import {Empty} from './components';
import {PriceReference} from './PriceReference';
import {State,useLoad} from './shared';
import {box,placement,plural,splitParts} from './factoryCatalogueView';
import './factory-catalogue.css';

type View='car'|'tree'|'plan'|'compare';
const PAGE=100;

export default function FactoryCatalogue({vehicle,overview,onSaved}:{vehicle:Row;overview:Row;onSaved:(v:Row)=>void}){
 const base='/vehicles/'+vehicle.id+'/factory-catalogue';
 const [view,setView]=useState<View>('car'),[node,setNode]=useState('');
 const open=(id:string)=>{setNode(id);setView('tree')};
 const views:[View,string][]=[['car','Характеристики'],['tree','Каталог і схеми'],['plan','План розбирання'],...(overview.diagnostics?[['compare','Порівняння'] as [View,string]]:[])];
 return <section className="fc" aria-label="Заводський каталог">
  <nav className="fc-views" aria-label="Заводський каталог: розділи">{views.map(([key,label])=><button type="button" key={key} aria-pressed={view===key} onClick={()=>setView(key)}>{label}</button>)}</nav>
  {view==='car'&&<Car vehicle={vehicle} overview={overview} onSaved={onSaved}/>}
  {view==='tree'&&<Tree base={base} overview={overview} node={node} onNode={setNode}/>}
  {view==='plan'&&<Plan base={base} onNode={open}/>}
  {view==='compare'&&<Comparison data={overview.diagnostics}/>}
 </section>;
}

function Car({vehicle,overview,onSaved}:{vehicle:Row;overview:Row;onSaved:(v:Row)=>void}){
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[done,setDone]=useState(false);
 const proposed:Row[]=done||vehicle.archived?[]:overview.suggestions;
 async function fill(){
  setBusy(true);setError('');
  try{const row=await api<Row>('/vehicles/'+vehicle.id+'/specifications','PATCH',Object.fromEntries(proposed.map(s=>[s.field,s.field==='engine_displacement_l'?Number(s.text):s.text])));setDone(true);onSaved(row)}
  catch(e){setError((e as Error).message)}finally{setBusy(false)}
 }
 return <>
  <div className="fc-car">
   {overview.image&&<figure><img src={overview.image.url} width={overview.image.width} height={overview.image.height} alt={overview.name+': заводське зображення'}/><figcaption>{overview.image.note}</figcaption></figure>}
   <div className="fc-panel"><h2>Характеристики за VIN</h2>
    <dl className="fc-facts">{overview.facts.map((f:Row)=><div key={f.key}><dt>{f.label}</dt><dd>{f.text}</dd></div>)}</dl>
   </div>
  </div>
  {proposed.length>0&&<div className="fc-panel fc-suggest"><div><strong>Порожні поля картки можна заповнити</strong><p>{proposed.map(s=>s.label+': '+s.text).join(' · ')}</p></div><button type="button" className="primary" disabled={busy} onClick={()=>void fill()}>{busy?'Зберігаємо…':'Заповнити порожні поля'}</button></div>}
  {done&&<p className="r1144-success" role="status">Порожні поля картки заповнено</p>}
  {error&&<p className="error" role="alert">{error}</p>}
  <div className="fc-panel"><h2>Заводська комплектація</h2>
   <p className="fc-note">Так авто вийшло з заводу. Фактичний стан і наявність деталей перевірте під час огляду.</p>
   <div className="fc-equipment">{overview.equipment.map((g:Row)=><Equipment key={g.group} group={g}/>)}</div>
  </div>
  {overview.private.length>0&&<details className="fc-panel fc-private"><summary>Серійні номери та реєстрація</summary><dl className="fc-facts">{overview.private.map((f:Row)=><div key={f.label}><dt>{f.label}</dt><dd>{f.text}</dd></div>)}</dl></details>}
 </>;
}

function Equipment({group}:{group:Row}){
 const has=group.items.filter((i:Row)=>i.present),no=group.items.filter((i:Row)=>!i.present);
 return <details><summary><span>{group.group}</span><small>{has.length}</small></summary>
  <ul>{has.map((i:Row)=><li key={i.name}><Check size={14} aria-hidden="true"/>{i.name}</li>)}</ul>
  {no.length>0&&<><h3>Не встановлено на заводі</h3><ul className="fc-absent">{no.map((i:Row)=><li key={i.name}><Minus size={14} aria-hidden="true"/>{i.name}</li>)}</ul></>}
 </details>;
}

function Tree({base,overview,node,onNode}:{base:string;overview:Row;node:string;onNode:(id:string)=>void}){
 const [query,setQuery]=useState(''),[found,setFound]=useState<Row|null>(null),[searchError,setSearchError]=useState('');
 const {data,error,loading}=useLoad<Row|null>(()=>node?api(base+'/nodes/'+node):Promise.resolve(null),[base,node]);
 useEffect(()=>{
  const q=query.trim();setSearchError('');
  if(q.length<3){setFound(null);return}
  const stop=new AbortController();
  const timer=setTimeout(()=>api<Row>(base+'/search?q='+encodeURIComponent(q),'GET',undefined,undefined,{signal:stop.signal}).then(setFound).catch(e=>{if(!stop.signal.aborted)setSearchError((e as Error).message)}),300);
  return()=>{clearTimeout(timer);stop.abort()};
 },[query,base]);
 const go=(id:string)=>{setQuery('');onNode(id)};
 const items:Row[]=node?data?.children||[]:overview.groups;
 return <div className="fc-panel">
  <label className="fc-search"><Search size={16} aria-hidden="true"/><input type="search" maxLength={80} value={query} placeholder="OEM-номер або назва деталі" aria-label="Пошук у заводському каталозі" onChange={e=>setQuery(e.target.value)}/></label>
  {searchError&&<p className="error" role="alert">{searchError}</p>}
  {found?<div className="fc-results"><p className="fc-note" role="status">{found.total?'Знайдено '+plural(found.total,'запис','записи','записів')+(found.total>found.items.length?', показано перші '+found.items.length:''):'Нічого не знайдено'}</p>
   {found.items.map((p:Row)=><button type="button" className="fc-result" key={p.node+p.id} onClick={()=>go(p.node)}><span><strong>{p.name}</strong><small>{p.path.map((c:Row)=>c.name).join(' › ')}</small></span><span className="fc-code">{p.oem||'без OEM'}</span><Fit part={p}/></button>)}
  </div>:<>
   <nav className="fc-crumbs" aria-label="Шлях у каталозі"><button type="button" disabled={!node} onClick={()=>onNode('')}>Усі групи</button>{data&&node&&data.path.map((c:Row,i:number)=><span key={c.id}><ChevronRight size={14} aria-hidden="true"/><button type="button" disabled={i===data.path.length-1} onClick={()=>onNode(c.id)}>{c.name}</button></span>)}</nav>
   <State error={error} loading={loading&&!!node}/>
   {!loading&&<>
    {items.length>0&&<ul className="fc-nodes">{items.map(c=><li key={c.id}><button type="button" disabled={!c.loaded} className={c.available?'':'fc-dim'} onClick={()=>onNode(c.id)}>{c.has_children?<Folder size={18} aria-hidden="true"/>:<FileSearch size={18} aria-hidden="true"/>}<span><strong>{c.name}</strong><small>{!c.loaded?'Не завантажено: '+(c.note||'інший варіант'):c.note?'Не для цього авто: '+c.note:c.has_children?'':plural(c.parts,'деталь','деталі','деталей')}</small></span></button></li>)}</ul>}
    {data&&node&&!data.children.length&&<Node key={data.id} base={base} node={data}/>}
   </>}
  </>}
 </div>;
}

function Fit({part}:{part:Row}){return <span className={'fc-badge fc-'+part.applicability}>{part.applicability_label}</span>}

function Node({base,node}:{base:string;node:Row}){
 const [number,setNumber]=useState(''),[failed,setFailed]=useState(false),list=useRef<HTMLDivElement>(null);
 const {fitting,other}=splitParts(node.parts),d=node.diagram;
 const numbers=new Set(node.parts.map((p:Row)=>p.number));
 function pick(key:string,scroll:boolean){
  setNumber(current=>current===key?'':key);
  if(scroll)list.current?.querySelector('[data-number="'+CSS.escape(key)+'"]')?.scrollIntoView({block:'nearest',behavior:'smooth'});
 }
 return <div className={'fc-node'+(d?.width?'':' fc-node--plain')}>
  {node.note&&<p className="notice">{node.note}</p>}
  {d?.width>0&&<figure className="fc-diagram">
   <svg viewBox={`0 0 ${d.width} ${d.height}`} role="group" aria-label="Схема вузла">
    {d.has_image&&!failed&&<image href={'/api/v1'+base+'/nodes/'+node.id+'/diagram'} width={d.width} height={d.height} onError={()=>setFailed(true)}/>}
    {d.hotspots.map((h:Row,i:number)=>{const b=box(h,d.width,d.height),linked=numbers.has(h.key),active=number===h.key;
     return <g key={i} className={'fc-spot'+(active?' active':'')+(linked?'':' fc-unlinked')} role={linked?'button':undefined} tabIndex={linked?0:undefined} aria-label={linked?'Позиція '+h.key:undefined} aria-pressed={linked?active:undefined}
      onClick={()=>linked&&pick(h.key,true)} onKeyDown={e=>{if(linked&&(e.key==='Enter'||e.key===' ')){e.preventDefault();pick(h.key,true)}}}>
      <rect {...b} rx={d.width*.004}/>{(!d.has_image||failed)&&<text x={b.x+b.width/2} y={b.y+b.height/2} fontSize={d.width*.02}>{h.key}</text>}
     </g>})}
   </svg>
   <figcaption>{d.has_image&&!failed?'Натисніть номер на схемі, щоб знайти деталь':'Показано розташування номерів. Зображення схеми ще не збережено.'}</figcaption>
  </figure>}
  <div className="fc-parts" ref={list}>
   {fitting.map(p=><Part key={p.id} part={p} active={!!number&&p.number===number} onPick={()=>pick(p.number,false)}/>)}
   {!fitting.length&&<p className="fc-note">Для цього авто в цьому вузлі немає деталей.</p>}
   {other.length>0&&<details open={!!number&&other.some(p=>p.number===number)&&!fitting.some(p=>p.number===number)}><summary>Інші варіанти: {other.length}</summary>{other.map(p=><Part key={p.id} part={p} active={!!number&&p.number===number} onPick={()=>pick(p.number,false)}/>)}</details>}
  </div>
 </div>;
}

function Part({part:p,active,onPick}:{part:Row;active:boolean;onPick:()=>void}){
 const place=placement(p);
 return <article className={'fc-part'+(active?' active':'')} data-number={p.number}>
  <button type="button" className="fc-number" aria-pressed={active} aria-label={'Показати на схемі позицію '+p.number} onClick={onPick}>{p.number||'—'}</button>
  <div><strong>{p.name}</strong>{place&&<small> · {place}</small>}<p><span className="fc-code">{p.oem||'без OEM'}</span>{p.quantity>1&&<small>за каталогом {p.quantity} шт.</small>}{p.detail&&<small>{p.detail}</small>}</p>{p.remark&&<p className="fc-remark">{p.remark}</p>}</div>
  <div className="fc-badges"><Fit part={p}/>{p.status==='excluded_from_sale'&&<span className="fc-badge">{p.status_label}</span>}</div>
 </article>;
}

function Plan({base,onNode}:{base:string;onNode:(id:string)=>void}){
 const [q,setQ]=useState(''),[term,setTerm]=useState(''),[category,setCategory]=useState(''),[status,setStatus]=useState(''),[priced,setPriced]=useState(false),[offset,setOffset]=useState(0);
 useEffect(()=>{const timer=setTimeout(()=>{setTerm(q.trim());setOffset(0)},300);return()=>clearTimeout(timer)},[q]);
 const {data,error,loading}=useLoad<Row>(()=>api(base+'/plan?'+new URLSearchParams({q:term,category,status,priced:String(priced),offset:String(offset),limit:String(PAGE)})),[base,term,category,status,priced,offset]);
 return <div className="fc-panel">
  <p className="notice">Це довідковий план за заводським каталогом. Він не змінює склад: деталь з’являється у залишках лише після підтвердженого надходження в розділі «Розбір і запчастини».</p>
  <div className="fc-filters">
   <label className="fc-search"><Search size={16} aria-hidden="true"/><input type="search" maxLength={80} value={q} placeholder="Назва або OEM" aria-label="Пошук у плані" onChange={e=>setQ(e.target.value)}/></label>
   <select aria-label="Категорія" value={category} onChange={e=>{setCategory(e.target.value);setOffset(0)}}><option value="">Усі категорії</option>{data?.categories.map((c:Row)=><option key={c.name} value={c.name}>{c.name} ({c.count})</option>)}</select>
   <select aria-label="Статус" value={status} onChange={e=>{setStatus(e.target.value);setOffset(0)}}><option value="">Усі статуси</option><option value="confirmed">Підтверджено</option><option value="candidate">Потребує перевірки</option><option value="unresolved">Немає типу в довіднику</option></select>
   {data?.priced>0&&<label className="fc-priced"><input type="checkbox" checked={priced} onChange={e=>{setPriced(e.target.checked);setOffset(0)}}/>З ринковим орієнтиром ({data?.priced})</label>}
  </div>
  <State error={error} loading={loading&&!data}/>
  {data&&<><p className="fc-note" role="status">{plural(data.total,'позиція','позиції','позицій')}</p>
   <div className={'fc-plan'+(data.priced>0?' fc-plan--priced':'')}>{data.items.map((p:Row)=><article key={p.id}>
    <div><strong>{p.name}</strong>{placement(p)&&<small> · {placement(p)}</small>}<small className="fc-path">{[p.category,p.subcategory].filter(Boolean).join(' › ')}</small>{p.part_of.length>0&&<small className="fc-path">Входить у вузол: {p.part_of.join(', ')}. Не оприбутковуйте окремо, якщо продаєте вузол цілим.</small>}</div>
    <div className="fc-codes">{p.oem.slice(0,3).map((c:string)=><span className="fc-code" key={c}>{c}</span>)}{p.oem_total>3&&<small>ще {p.oem_total-3}</small>}{p.oem_total>1&&<small>варіанти однієї деталі</small>}</div>
    <div className="fc-badges"><span className={'fc-badge fc-'+p.status}>{p.status_label}</span><span className={'fc-badge fc-'+p.fitment}>{p.fitment_label}</span></div>
    {data.priced>0&&<div className="fc-price">{p.reference?<PriceReference value={p.reference}/>:<small>Орієнтира немає</small>}</div>}
    {p.nodes[0]&&<button type="button" className="text-button" onClick={()=>onNode(p.nodes[0].id)}>Схема</button>}
   </article>)}</div>
   {!data.items.length&&<Empty title="Позицій не знайдено"/>}
   {data.total>PAGE&&<div className="fc-pager"><button type="button" disabled={!offset} onClick={()=>setOffset(offset-PAGE)}>Назад</button><span>{offset+1}–{Math.min(offset+PAGE,data.total)} із {data.total}</span><button type="button" disabled={offset+PAGE>=data.total} onClick={()=>setOffset(offset+PAGE)}>Далі</button></div>}
  </>}
 </div>;
}

const ROWS:[string,string][]=[['categories','Категорії'],['groups','Групи'],['nodes','Вузли зі схемами'],['types','Типи деталей'],['positions','Практичні позиції'],['types_with_oem','Типи з OEM'],['oem','OEM у практичних позиціях'],['oem_catalogue','Усі OEM каталогу, що підходять авто'],['confirmed_positions','Позиції з підтвердженою функцією'],['candidate_positions','Потребують перевірки'],['untyped_positions','Немає типу в довіднику'],['with_alternatives','Позиції з варіантами OEM'],['market','Позиції з ринковим орієнтиром']];
function Comparison({data}:{data:Row}){
 const c=data.comparison;
 if(!c?.a)return <div className="fc-panel"><Empty title="Порівняння ще не сформовано"/></div>;
 const cell=(v:unknown)=>typeof v==='number'?v.toLocaleString('uk-UA'):'—',o=c.overlap;
 return <div className="fc-panel"><h2>Порівняння каталогів</h2>
  <div className="fc-scroll"><table><thead><tr><th scope="col">Показник</th>{['a','b','c'].map(k=><th scope="col" key={k}>{c[k].title}</th>)}</tr></thead>
   <tbody>{ROWS.filter(([k])=>['a','b','c'].some(s=>c[s][k]!=null)).map(([k,label])=><tr key={k}><th scope="row">{label}</th>{['a','b','c'].map(s=><td key={s}>{cell(c[s][k])}</td>)}</tr>)}</tbody></table></div>
  <dl className="fc-facts"><div><dt>OEM є в обох</dt><dd>{cell(o.oem_in_both)}</dd></div><div><dt>З них підходять цьому авто</dt><dd>{cell(o.oem_in_both_usable)}</dd></div><div><dt>Та сама функція деталі</dt><dd>{cell(o.same_function)}</dd></div><div><dt>Інша функція (конфлікт)</dt><dd>{cell(o.other_function.length)}</dd></div><div><dt>Нові типи для CarPot</dt><dd>{cell(c.c.new_types)}</dd></div><div><dt>Типи, що отримали OEM</dt><dd>{cell(c.c.types_gained_oem)}</dd></div></dl>
  <p className="fc-note"><CircleHelp size={14} aria-hidden="true"/> {c.note}</p>
 </div>;
}
