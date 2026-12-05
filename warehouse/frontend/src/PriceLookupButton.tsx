import {useEffect,useRef,useState} from 'react';
import {api,money,type Row} from './api';
import {useCan} from './permissions';
import './price-lookup.css';

const statuses={
 searching:'Шукаємо ціну…',
 found:'Ціну знайдено',
 waiting:'Очікуємо оновлення…',
 not_enough:'Недостатньо пропозицій',
 unavailable:'Ціна тимчасово недоступна',
};
const reasons:Record<string,string>={
 choose_one_oem:'Вкажіть один OEM-номер.',
 oem_or_maker_missing:'Потрібні OEM-номер і марка донора.',
 part_facts_missing:'Уточніть дані деталі або донора.',
};
type Reference={
 state:keyof typeof statuses;
 amount?:string|null;
 currency?:string|null;
 minimum?:string|null;
 maximum?:string|null;
 offer_count?:number;
 single_offer?:boolean;
 observed_to?:string|null;
 observed?:string|null;
 answered_at?:string|null;
 stale?:boolean;
 reason?:string;
};
type Answer={used:Reference;new:Reference;refresh_after:number|null};
const dateFormat=new Intl.DateTimeFormat('uk-UA',{timeZone:'Europe/Kyiv'});

function PriceResult({title,value}:{title:string;value:Reference}){
 const {amount,currency,minimum,maximum}=value;
 const stamp=value.observed_to||value.observed||value.answered_at;
 const date=stamp&&Number.isFinite(Date.parse(stamp))?dateFormat.format(new Date(stamp)):null;
 const status=value.stale?'Дані застаріли':statuses[value.state];
 return <div className="price-lookup-block">
  <dt>{title}</dt>
  <dd>
   {amount!=null&&currency&&<strong>{money(amount,currency)}</strong>}
   {(value.state!=='found'||amount==null)&&<small>{status}</small>}
   {value.single_offer&&<small>1 пропозиція</small>}
   {minimum!=null&&maximum!=null&&currency&&<small>{money(minimum,currency)} – {money(maximum,currency)}</small>}
   {!value.single_offer&&!!value.offer_count&&<small>Пропозицій: {value.offer_count}</small>}
   {date&&<small>Дані за {date}</small>}
   {value.reason&&reasons[value.reason]&&<small>{reasons[value.reason]}</small>}
  </dd>
 </div>;
}

export default function PriceLookupButton({part}:{part:Row}){
 const can=useCan();
 if(!part.id||part.catalogue_only||!can('inventory.view')||!can('catalog.view'))return null;
 return <PriceLookup key={part.id} partId={String(part.id)}/>;
}

function PriceLookup({partId}:{partId:string}){
 const [data,setData]=useState<Answer|null>(null);
 const [progress,setProgress]=useState('');
 const [message,setMessage]=useState('');
 const pending=useRef<AbortController|null>(null);
 const timer=useRef(0);
 useEffect(()=>()=>{pending.current?.abort();window.clearTimeout(timer.current);},[]);

 const checkPending=!!data?.refresh_after;
 // The API can force a new search for the used reference.
 const refresh=!checkPending&&data?.used.amount!=null;
 const hasPrice=data?.new.amount!=null||data?.used.amount!=null;
 const buttonLabel=checkPending?'Перевірити результат':refresh?'Оновити вживану ціну':hasPrice?'Перевірити ціни ще раз':data?'Повторити пошук':'Взнати ціни';

 function ask(){
  if(pending.current)return;
  const request=new AbortController();
  pending.current=request;
  setProgress(refresh?'Оновлюємо ціну…':checkPending?'Перевіряємо результат…':'Шукаємо ціни…');
  setMessage('');
  const path='/parts/'+encodeURIComponent(partId)+'/price-lookup';

  function finish(){
   pending.current=null;
   setProgress('');
  }
  async function read(method:'GET'|'POST',attempt=0){
   try{
    const answer=await api<Answer>(path,method,method==='POST'?{refresh}:undefined,undefined,{signal:request.signal});
    if(request.signal.aborted)return;
    setData(answer);
    if(answer.refresh_after&&attempt<24){
     timer.current=window.setTimeout(()=>void read('GET',attempt+1),answer.refresh_after*1000);
     return;
    }
    if(answer.refresh_after)setMessage('Пошук триває. Перевірте результат згодом.');
   }catch{
    if(request.signal.aborted)return;
    setMessage(method==='GET'?'Не вдалося перевірити результат. Спробуйте ще раз.':'Не вдалося взнати ціни. Спробуйте ще раз.');
   }
   finish();
  }

  void read(checkPending?'GET':'POST');
 }

 return <section className="price-lookup" aria-label="Пошук цін">
  <button type="button" className="price-lookup-button" onClick={ask} disabled={!!progress}>
   {progress||buttonLabel}
  </button>
  <span className="price-lookup-progress" role="status">{progress}</span>
  <div aria-live="polite" className="price-lookup-feedback">
   {message&&<p>{message}</p>}
   {data&&<dl>
    <PriceResult title="Вживана · ринок" value={data.used}/>
    <PriceResult title="Нова · за каталогом" value={data.new}/>
   </dl>}
  </div>
 </section>;
}
