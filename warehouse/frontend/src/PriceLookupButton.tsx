import {useEffect,useRef,useState} from 'react';
import {api,money,type Row} from './api';
import {useCan} from './permissions';
import './price-lookup.css';

type Reference={state:'searching'|'found'|'waiting'|'not_enough'|'unavailable';label:string;amount?:string|null;currency?:string|null;minimum?:string|null;maximum?:string|null;
 offer_count?:number;single_offer?:boolean;observed_to?:string|null;observed?:string|null;answered_at?:string|null;stale?:boolean;pending?:boolean;note?:string;
 equivalent_note?:string;provenance?:string;reason?:string};
type Answer={used:Reference;new:Reference;own:{amount:string|null;currency:string|null};refresh_after:number|null;checked_at:string};
const PROVENANCE:Record<string,string>={shared_base:'Спільна база цін',price_worker:'Price Worker (Debian)',partsbond_catalogue:'Каталог PartsBond',partsbond_baseinfo:'PartsBond BaseInfo'};
const REASONS:Record<string,string>={choose_one_oem:'Вкажіть один OEM-номер: платний запит робимо лише для підтвердженого номера',oem_or_maker_missing:'Потрібні OEM-номер і марка донора',part_facts_missing:'Не вистачає даних деталі або донора'};
const day=(value?:string|null)=>value?new Date(value).toLocaleDateString('uk-UA',{timeZone:'Europe/Kyiv'}):'';

function Block({title,value}:{title:string;value?:Reference}){
 if(!value)return null;
 const date=value.observed_to||value.observed||value.answered_at;
 return <div className={'price-lookup-block price-lookup-'+value.state}>
  <dt>{title}</dt>
  <dd>
   <span className="price-lookup-state" role="status">{value.label}{value.stale?' · дані застаріли':''}</span>
   {value.amount&&value.currency&&<strong>{money(value.amount,value.currency)}</strong>}
   {value.amount&&value.single_offer&&<small>Одна пропозиція, не середнє значення</small>}
   {value.minimum&&value.maximum&&value.currency&&<small>Діапазон {money(value.minimum,value.currency)} – {money(value.maximum,value.currency)}{value.offer_count?` · ${value.offer_count} пропоз.`:''}</small>}
   {date&&<small>Дата: {day(date)}</small>}
   {value.note&&<small>{value.note}</small>}
   {value.amount&&value.equivalent_note&&<small>{value.equivalent_note}</small>}
   {value.reason&&<small>{REASONS[value.reason]||''}</small>}
   {value.provenance&&<small className="price-lookup-admin">Джерело: {PROVENANCE[value.provenance]||value.provenance}</small>}
  </dd>
 </div>;
}

/** «Взнати ціни»: used market and new original for one stock part. Never changes the own selling price. */
export default function PriceLookupButton({part}:{part:Row}){
 const can=useCan();
 const [data,setData]=useState<Answer|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const timer=useRef(0),tries=useRef(0),alive=useRef(true);
 useEffect(()=>{alive.current=true;setData(null);setError('');return()=>{alive.current=false;window.clearTimeout(timer.current);};},[part.id]);
 function follow(answer:Answer){
  window.clearTimeout(timer.current);
  if(!answer.refresh_after||tries.current>=24)return;          // about two minutes of automatic refresh, then the button again
  tries.current++;
  timer.current=window.setTimeout(()=>{void api<Answer>('/parts/'+encodeURIComponent(String(part.id))+'/price-lookup').then(next=>{if(alive.current){setData(next);follow(next);}}).catch(()=>{/* the last answer stays */});},answer.refresh_after*1000);
 }
 async function ask(refresh=false){
  if(busy)return;
  setBusy(true);setError('');tries.current=0;
  try{const answer=await api<Answer>('/parts/'+encodeURIComponent(String(part.id))+'/price-lookup','POST',{refresh});if(alive.current){setData(answer);follow(answer);}}
  catch(e){if(alive.current)setError(e instanceof Error?e.message:'Не вдалося взнати ціни');}
  finally{if(alive.current)setBusy(false);}
 }
 if(!part.id||part.catalogue_only||!can('inventory.view')||!can('catalog.view'))return null;
 return <section className="price-lookup" aria-label="Взнати ціни">
  <button type="button" className="price-lookup-button" onClick={()=>ask()} disabled={busy}>{busy?'Пошук ціни…':'Взнати ціни'}</button>
  {error&&<p role="alert">{error}</p>}
  {data&&<dl aria-live="polite">
   <Block title="Нова оригінальна" value={data.new}/>
   <Block title="Вживана, ринок" value={data.used}/>
   <div className="price-lookup-block"><dt>Моя ціна</dt><dd>{data.own.amount&&data.own.currency?<strong>{money(data.own.amount,data.own.currency)}</strong>:<span>Не вказано</span>}<small>Автоматично не змінюється</small></dd></div>
  </dl>}
  {data&&!data.refresh_after&&data.used.state==='found'&&<button type="button" className="price-lookup-refresh" onClick={()=>ask(true)} disabled={busy}>Оновити вживану ціну</button>}
 </section>;
}
