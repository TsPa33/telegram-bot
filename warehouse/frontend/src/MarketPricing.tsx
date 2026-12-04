import {storedPriceReferenceEnabled} from './marketReferenceEnabled';
import {useContext,useEffect,useRef,useState} from 'react';
import {api,ApiError,labels,priceCurrency,type Row} from './api';
import {TeamIdentity,useCan} from './permissions';
import {PriceReference} from './PriceReference';
import './pricing.css';
export const pricesChanged=()=>{window.dispatchEvent(new Event('warehouse:prices-changed'));window.dispatchEvent(new Event('warehouse:inventory-changed'));};
export function useMarketPrices(ids:string[]){
 const can=useCan(),key=[...new Set(ids)].sort().join(','),[rows,setRows]=useState<Record<string,Row>>({}),[error,setError]=useState(''),[generation,setGeneration]=useState(0);
 const enabled=storedPriceReferenceEnabled&&can('catalog.view')&&!!key;
 const requestKey=JSON.stringify([key,generation]);
 const [resolved,setResolved]=useState('');
 useEffect(()=>{const refresh=()=>setGeneration(n=>n+1);window.addEventListener('warehouse:prices-changed',refresh);return()=>window.removeEventListener('warehouse:prices-changed',refresh);},[]);
 useEffect(()=>{
  let active=true;setError('');setRows({});
  if(!enabled){setResolved('');return;}
  const timer=setTimeout(async()=>{
   try{
    const found:Record<string,Row>={};const all=key.split(',');
    for(let i=0;i<all.length;i+=200){
     const r=await api('/pricing/guidance','POST',{ids:all.slice(i,i+200)});
     if(!active)return;
     for(const row of r.items)found[row.part_id]=row;
    }
    if(active){setRows({...found});setResolved(requestKey);}
    // The first question about a model waits for the stored price base; only those rows are asked again.
    for(let attempt=0;attempt<20;attempt++){
     const pending=all.filter(id=>found[id]?.reference?.status==='preparing').slice(0,200);
     if(!active||!pending.length)break;
     await new Promise(done=>setTimeout(done,3000));
     if(!active)return;
     const r=await api('/pricing/guidance','POST',{ids:pending}).catch(()=>null);
     for(const row of r?.items||[])found[row.part_id]=row;
     if(active)setRows({...found});
    }
   }catch(e){if(active){setRows({});setError((e as Error).message);}}
   finally{if(active)setResolved(requestKey);}
  },100);
  return()=>{active=false;clearTimeout(timer);};
 },[key,requestKey,enabled]);
 const loading=enabled&&resolved!==requestKey;
 return {rows:loading?{}:rows,error:loading?'':error,loading,refresh:()=>setGeneration(n=>n+1)};
}
export function SellerPriceEditor({part,initialOpen=false,compact=false,onSaved,deferRefresh=false}:{part:Row;initialOpen?:boolean;compact?:boolean;onSaved?:(row:Row)=>void;deferRefresh?:boolean}){
 const can=useCan(),identity=useContext(TeamIdentity),scope=JSON.stringify([identity?.id,identity?.workspace_account_id||identity?.id,part.id]),storage='warehouse.seller-price.1:'+scope;
 const [open,setOpen]=useState(initialOpen),[amount,setAmount]=useState(part.selling_price??''),[currency,setCurrency]=useState(priceCurrency(part)),[context,setContext]=useState<Row|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[pending,setPending]=useState<Row|null>(null),[saved,setSaved]=useState<Row|null>(null);const guard=useRef(false);
 useEffect(()=>{setContext(null);setSaved(null);setAmount(part.selling_price??'');setCurrency(priceCurrency(part));setError('');setPending(null);try{const r=JSON.parse(sessionStorage.getItem(storage)||'null');if(r?.scope===scope&&r.body&&/^[a-f0-9-]{36}$/.test(r.body.request_key)){setPending(r.body);setOpen(true);setAmount(r.body.selling_price??'');setCurrency(r.body.currency);}}catch{setError('Не вдалося відновити збережений запит.');}},[scope]);
 useEffect(()=>setSaved(null),[part.selling_price,part.currency]);
 async function current(preserve=false){if(guard.current)return;guard.current=true;setError('');setBusy(true);try{const r=await api('/parts/'+part.id+'/price-context');setContext(r);if(!preserve&&!JSON.parse(sessionStorage.getItem(storage)||'null')?.body){setAmount(r.selling_price??'');setCurrency(priceCurrency(r));}setOpen(true);}catch(e){setError((e as Error).message);}finally{guard.current=false;setBusy(false);}}
 useEffect(()=>{if(initialOpen)current();},[scope,initialOpen]);
 async function send(clear=false){if(guard.current)return;guard.current=true;setBusy(true);setError('');try{let body=pending;if(!body){if(!context)throw Error('Спочатку перечитайте поточну ціну');const value=clear?'':String(amount).replace(',','.').trim();if(value&&!/^\d{1,12}(\.\d{1,2})?$/.test(value))throw Error('Вкажіть суму з точністю до двох знаків');body={selling_price:value||null,currency,expected_token:context.price_token,request_key:crypto.randomUUID()};sessionStorage.setItem(storage,JSON.stringify({scope,body}));setPending(body);}await api('/parts/'+part.id+'/price','PATCH',body);const latest=await api('/parts/'+part.id);const latestPrice=await api('/parts/'+part.id+'/price-context');const row={...latest,selling_price:latestPrice.selling_price,currency:latestPrice.currency,price_token:latestPrice.price_token};sessionStorage.removeItem(storage);setPending(null);setSaved(row);setContext({selling_price:row.selling_price,currency:row.currency,price_token:row.price_token});setAmount(row.selling_price??'');setCurrency(row.currency);setOpen(false);if(!deferRefresh)pricesChanged();onSaved?.(row);}catch(e){if(e instanceof ApiError&&e.status<500){sessionStorage.removeItem(storage);setPending(null);}setError(e instanceof TypeError?'З’єднання перервано. Повторіть збережений запит; ціна не запишеться двічі.':(e as Error).message);}finally{guard.current=false;setBusy(false);}}
 const shown=saved||part;
 return <div data-price-state={shown.selling_price==null?"missing":"set"} className={compact?"seller-pricing ux1-seller":"seller-pricing"}><button className="text-button" type="button" disabled={!can('parts.change_price')||busy||part.archived} onClick={()=>open?setOpen(false):current()} aria-label={`Моя ціна ${compact?part.name:part.id}`}>{!compact&&"Моя ціна: "}{shown.selling_price==null?'Не встановлено':`${shown.selling_price} ${shown.currency}`}</button>{open&&<form onSubmit={e=>{e.preventDefault();send();}} aria-label={`Власна ціна ${compact?part.name:part.id}`}><label>Моя ціна<input aria-label="Моя ціна" inputMode="decimal" value={amount} disabled={!!pending||busy||!context} onChange={e=>setAmount(e.target.value)}/></label><label>Валюта<select aria-label="Валюта моєї ціни" value={currency} disabled={!!pending||busy||!context} onChange={e=>setCurrency(e.target.value)}><option>UAH</option><option>USD</option></select></label>{context&&<small>Поточна ціна: {context.selling_price??'не встановлено'} {context.currency}</small>}<div className="pricing-actions"><button disabled={busy||(!context&&!pending)}>{pending?'Перевірити збережений запит':'Зберегти мою ціну'}</button><button type="button" className="secondary" disabled={busy||!!pending||!context} onClick={()=>send(true)}>Очистити ціну</button><button type="button" className="secondary" disabled={busy||!!pending} onClick={()=>current(!!context)}>Перечитати поточну ціну</button></div></form>}{error&&<p role="alert">{error}</p>}</div>;
}
const marketMoney=(amount:string,currency:string)=>new Intl.NumberFormat('uk-UA',{
 style:'currency',currency,maximumFractionDigits:2,
}).format(Number(amount));
export function MarketPriceCard({part,guidance,onSaved}:{part:Row;guidance?:Row;onSaved?:(row:Row)=>void}){
 if(!storedPriceReferenceEnabled)return <SellerPriceEditor part={part} onSaved={onSaved}/>;
 const g=guidance;
 const actual=g?{...part,selling_price:g.seller_price,currency:g.seller_currency}:part;
 return <div className="market-pricing" aria-label={`Ціни ${part.id}`}>
  <div>
   <strong>Ринковий орієнтир</strong>
   {!g?<small>Завантажуємо ціни…</small>:g.reference?<PriceReference value={g.reference}/>:g.level==='D'?<small>Немає даних про ціни</small>:null}
   {g?.cohorts?.map((c:Row)=><div className="market-cohort" key={c.id}>
    {c.level==='A'?<><strong className="market-amount">{marketMoney(c.median,c.currency)}</strong>
     <small>{marketMoney(c.minimum,c.currency)} – {marketMoney(c.maximum,c.currency)} · Пропозицій: {c.offer_count}</small></>:
     <><small>Мало пропозицій</small><span>{c.examples.map((e:Row)=>marketMoney(e.amount,e.currency)).join(' · ')}</span></>}
    <small>Оновлено {new Date(c.observed_at).toLocaleDateString('uk-UA',{timeZone:'Europe/Kyiv'})}</small>
   </div>)}
   {g&&g.example_count>0&&<details className="market-examples" open={g.level==='C'}><summary>Схожі ціни ({g.example_count})</summary>
    {g.examples.map((e:Row,i:number)=><small key={i}>{marketMoney(e.amount,e.currency)} · {labels[e.condition]||'Стан невідомий'}</small>)}
   </details>}
  </div>
  <div><strong>Моя ціна</strong><SellerPriceEditor part={actual} compact onSaved={onSaved}/></div>
 </div>;
}
export function PartsValuation({vehicleId,revision}:{vehicleId:string;revision:string}){
 const can=useCan(),[row,setRow]=useState<Row|null>(null),[error,setError]=useState(''),[stamp,setStamp]=useState(0);
 useEffect(()=>{const refresh=()=>setStamp(n=>n+1);window.addEventListener('warehouse:prices-changed',refresh);return()=>window.removeEventListener('warehouse:prices-changed',refresh);},[]);
 useEffect(()=>{let active=true;if(!can('analytics.financial')||!can('analytics.view'))return;api('/vehicles/'+vehicleId+'/parts-valuation').then(r=>{if(active){setRow(r);setError('');}}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[vehicleId,revision,stamp,can('analytics.financial'),can('analytics.view')]);
 if(!can('analytics.financial')||!can('analytics.view'))return null;
 return <details className="parts-valuation"><summary>Вартість запчастин</summary>{error&&<p role="alert">{error}</p>}{!row&&!error&&<p>Обчислення оцінки…</p>}{row?.by_currency.map((b:Row)=><div key={b.currency}><strong>{b.currency}</strong><p>За моїми цінами: {b.own_total??'не визначено'} · без власної ціни: {b.own_unpriced}</p><p>За перевіреним ринком: {b.market_total??'не визначено'} · без ринкової оцінки: {b.market_unpriced}</p><p>Покриття ринкової оцінки: {b.market_coverage_percent}%</p><small>Резерв уже включений у суму: {b.reserved_units} од.; власна оцінка резерву {b.own_reserved??'не визначено'}, ринкова {b.market_reserved??'не визначено'}. Вільний залишок: {b.units-b.reserved_units} од.</small></div>)}<p>Інформаційна оцінка непроданого активного асортименту. Це не виручка, прибуток чи собівартість. Валюти не підсумовуються.</p></details>;
}
