import {useEffect,useRef,useState} from 'react';
import {api,type Row} from './api';
import {useCan} from './permissions';
import {KnownVehiclePicker,type OracleVehicle} from './OracleVehiclePicker';
import './vin-intake.css';
import './vehicle-refinement.css';

type Field={path:string;label:string;kind:'yes_no'|'choice';value:boolean|string|null;choices?:{value:string;label:string}[]};
type Answer=boolean|string|null;

const certainties={
 confirmed:'Підтверджено джерелом',
 constructive:'Визначено за конструкцією',
 undetermined:'Не визначено',
} as const;

export function CertaintyBadge({value}:{value?:string|null}) {
 const text=certainties[value as keyof typeof certainties];
 return text?<small className={'certainty-badge is-'+value} title="Фізичну наявність підтверджує огляд автомобіля">{text}</small>:null;
}

/** Counts of the pinned catalogue and optional questions about this vehicle. Nothing has to be answered. */
export default function VehicleRefinement({vehicle,onSaved}:{vehicle:Row;onSaved:()=>void}) {
 const can=useCan();
 const disclosure=useRef<HTMLDetailsElement>(null);
 const [data,setData]=useState<Row|null>(null),[q,setQ]=useState(''),[draft,setDraft]=useState<Record<string,Answer>>({});
 const [choosing,setChoosing]=useState(false),[choice,setChoice]=useState<OracleVehicle|null>(null);
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[done,setDone]=useState(''),[revision,setRevision]=useState(0);
 useEffect(()=>{
  const controller=new AbortController();
  const timer=window.setTimeout(()=>{
   api<Row>(`/vehicles/${vehicle.id}/catalogue-refinement?q=${encodeURIComponent(q.trim())}`,'GET',undefined,undefined,{signal:controller.signal})
    .then(result=>{if(!controller.signal.aborted)setData(result);})
    .catch(e=>{if(!controller.signal.aborted)setError((e as Error).message);});
  },q?300:0);
  return()=>{window.clearTimeout(timer);controller.abort();};
 },[vehicle.id,q,revision]);
 if(!data?.available)return null;
 const editable=data.editable&&!vehicle.archived&&can('vehicles.edit')&&can('dismantling.manage');
 const changed=Object.keys(draft).length;
 const canChooseModification=editable&&data.identified===false&&can('catalog.view');
 async function save(answers:Record<string,Answer>,modification?:OracleVehicle) {
  if(busy)return;
  setBusy(true);setError('');setDone('');
  try{
   const result=await api(`/vehicles/${vehicle.id}/catalogue-refinement`,'POST',{expected:data!.content_sha256,answers,
    ...(modification?{modification:{identity:modification.identity,manufacturer:modification.manufacturer,model:modification.model}}:{})});
   setDraft({});setChoosing(false);setChoice(null);setRevision(n=>n+1);
   setDone(`План оновлено: додано ${result.added}, прибрано з плану ${result.excluded}, збережено оброблених ${result.kept}`);
   onSaved();
  }catch(e){setError((e as Error).message);setRevision(n=>n+1);}
  finally{setBusy(false);}
 }
 const field=(f:Field)=>{
  const current=f.path in draft?draft[f.path]:f.value;
  return <label key={f.path}>{f.label}
   <select disabled={busy} value={current==null?'':String(current)} onChange={e=>{
    const value=e.target.value===''?null:f.kind==='yes_no'?e.target.value==='true':e.target.value;
    setDraft(old=>{const next={...old};if(value===f.value)delete next[f.path];else next[f.path]=value;return next;});
   }}>
    <option value="">Не знаю</option>
    {f.kind==='yes_no'?<><option value="true">Так</option><option value="false">Ні</option></>:
     f.choices?.map(c=><option key={c.value} value={c.value}>{c.label}</option>)}
   </select>
  </label>;
 };
 return <div className="vehicle-refinement">
  <div className="part-catalogue-summary">
   <p aria-label="Достовірність каталогу">
    Типів деталей: підтверджено джерелом {data.counts.confirmed} · визначено за конструкцією {data.counts.constructive} · не визначено {data.counts.undetermined}
   </p>
   {editable&&data.factory_data&&<div className="part-modification-hint">
    <span>Для цього VIN є заводський каталог: {data.factory_data.parts} деталей із номерами OEM. Склад, ціни й оброблені позиції не зміняться</span>
    <button type="button" className="secondary" disabled={busy} onClick={()=>void save({})}>{busy?'Оновлюємо…':'Доповнити план'}</button>
   </div>}
   {canChooseModification&&<div className="part-modification-hint">
    <span>Мало запчастин? Уточніть модифікацію автомобіля для отримання повнішого каталогу</span>
    <button type="button" className="secondary" disabled={busy} onClick={()=>{
     setChoosing(true);
     if(disclosure.current)disclosure.current.open=true;
    }}>Вказати модифікацію</button>
   </div>}
  </div>
  {editable&&<details ref={disclosure}>
   <summary>Уточнити комплектацію (необов’язково)</summary>
   {!!data.answers.length&&<ul aria-label="Уточнені характеристики">{data.answers.map((a:Row)=><li key={a.path}>
    {a.label}: {a.value===true?'так':a.value===false?'ні':String(a.value_label??a.value)}
    <button type="button" className="secondary" disabled={busy} onClick={()=>void save({[a.path]:null})}>Скасувати</button>
   </li>)}</ul>}
   {data.suggestions.map((group:Row)=><details key={group.id} className="refinement-group"><summary>{group.text}</summary><div className="refinement-fields">{group.fields.map(field)}</div></details>)}
   {canChooseModification&&<div className="vin-intake">
    <button type="button" className="secondary" onClick={()=>setChoosing(v=>!v)}>{choosing?'Закрити вибір':'Вибрати модифікацію з довідника'}</button>
    {choosing&&<><KnownVehiclePicker vehicle={vehicle} disabled={busy} onChange={setChoice}/>
     <button type="button" className="primary" disabled={!choice||busy} onClick={()=>void save({},choice!)}>{busy?'Оновлюємо…':'Додати дані модифікації'}</button></>}
   </div>}
   <label>Знайти деталь, якої немає у плані<input type="search" value={q} maxLength={100} onChange={e=>setQ(e.target.value)}/></label>
   {!!q.trim()&&!data.found.length&&<p>Нічого не знайдено</p>}
   {data.found.map((item:Row)=><fieldset key={item.canonical_type_id}><legend>{item.name_uk}</legend>{item.fields.map(field)}</fieldset>)}
   <button type="button" className="primary" disabled={busy||!changed} onClick={()=>void save(draft)}>{busy?'Оновлюємо…':'Оновити план'}</button>
  </details>}
  {done&&<p role="status">{done}</p>}
  {error&&<p role="alert">{error}</p>}
 </div>;
}
