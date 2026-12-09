import {useState} from 'react';
import {Check, CircleAlert, LoaderCircle} from 'lucide-react';
import {api} from './api';

/** Shared factory catalogue of one VIN (PartsBond), as GET /vehicles/vin/partsbond/epc describes it. */
export type PartsBondJob={
  status:'queued'|'running'|'building'|'ready'|'stopped'|'failed'|'interrupted';
  stage?:string; total?:number|null; loaded?:number; refused?:number; structures?:number; spent?:number;
  reason?:string|null; message?:string|null; package?:{parts:number;oem:number;tree:{leaves:number;loaded:number;complete:boolean}};
};
export type PartsBondState={
  vin:string; paid_allowed:boolean; uncertain:number; job:PartsBondJob|null;
  saved:{vin:boolean;tree:boolean;structures:number;nodes_total:number;nodes_loaded:number;complete:boolean};
  package:{sha256:string;identity:{source_modification_id:number;name?:string};parts:number;complete?:boolean|null;
    nodes_total?:number|null;nodes_loaded?:number|null}|null;
  estimate:{credits:number;exact:boolean;requests:number|null};
  budget?:{available_credits:number;budget_credits:number;reserved_credits:number;api_enabled:boolean};
  vin_attempt?:{status:string;provider_code:number|null;provider_message:string|null;can_release:boolean;can_retry:boolean};
};

export const VIN_CREDITS=80;
export type StageKey='local'|'vehicle'|'characteristics'|'catalogue'|'oem'|'plan'|'save';
export type StageState='pending'|'active'|'done'|'skipped'|'error';
export type Stages=Partial<Record<StageKey,{state:StageState;detail?:string}>>;
const labels:[StageKey,string][]=[
  ['local','Перевіряємо локальну базу CarPot'],
  ['vehicle','Визначаємо автомобіль'],
  ['characteristics','Отримуємо заводські характеристики'],
  ['catalogue','Завантажуємо каталог запчастин'],
  ['oem','Обробляємо OEM'],
  ['plan','Формуємо план розбору'],
  ['save','Зберігаємо автомобіль'],
];

/** Real stages only: a counter appears when the server knows it, never an invented percentage. */
export function IntakeStages({stages}:{stages:Stages}){
  return <ol className="vin-stages" aria-label="Етапи додавання автомобіля">
    {labels.map(([key,label])=>{
      const item=stages[key]||{state:'pending' as StageState};
      const Icon=item.state==='done'||item.state==='skipped'?Check:item.state==='error'?CircleAlert:item.state==='active'?LoaderCircle:null;
      return <li key={key} className={'vin-stage vin-stage-'+item.state} aria-current={item.state==='active'?'step':undefined}>
        <span className="vin-stage-mark" aria-hidden="true">{Icon?<Icon size={15}/>:null}</span>
        <span className="vin-stage-text">{label}{item.detail&&<small>{item.detail}</small>}</span>
      </li>;
    })}
  </ol>;
}

export function activeLabel(stages:Stages|null){
  const found=labels.find(([key])=>stages?.[key]?.state==='active');
  return found?found[1]+'…':null;
}

export function jobStages(job:PartsBondJob|null|undefined, before:Stages):Stages{
  if(!job)return before;
  const nodes=job.total?`${job.loaded??0}/${job.total} вузлів`:job.structures?`гілок каталогу: ${job.structures}`:'';
  const stopped=['stopped','failed','interrupted'].includes(job.status);
  if(job.status==='ready')return {...before,catalogue:{state:'done',detail:nodes},oem:{state:'done',detail:job.package?`${job.package.parts} позицій, ${job.package.oem} OEM`:''}};
  if(job.status==='building')return {...before,catalogue:{state:'done',detail:nodes},oem:{state:'active'}};
  return {...before,catalogue:{state:stopped?'error':'active',detail:nodes||(stopped?'':'отримуємо структуру')}};
}

export const sleep=(ms:number)=>new Promise(resolve=>window.setTimeout(resolve,ms));

export async function readCatalogue(vin:string){
  return api<PartsBondState>('/vehicles/vin/partsbond/epc?vin='+encodeURIComponent(vin));
}

export type CataloguePlan={action:'none'|'build'|'fetch'|'complete';credits:number;exact:boolean;text:string;warning?:string};

/** What adding this VIN with the chosen modification would do with the shared factory catalogue. */
export function cataloguePlan(state:PartsBondState|null|undefined, modification:number|undefined):CataloguePlan{
  const none=(text:string):CataloguePlan=>({action:'none',credits:0,exact:true,text});
  if(!state||!modification)return none('');
  const pkg=state.package;
  if(pkg&&pkg.identity.source_modification_id!==modification)
    return none('Заводський каталог цього VIN збережено для іншої модифікації. Оберіть її, щоб отримати запчастини та OEM з каталогу.');
  const available=state.budget?.available_credits;
  const short=(need:number)=>available!=null&&available<need?
    `Внутрішнього бюджету недостатньо: потрібно ${need}, доступно ${available} кредитів. Завантаження зупиниться з усіма вже отриманими даними; продовжити можна після погодження бюджету в CRM.`:undefined;
  if(pkg){
    if(pkg.complete===false&&state.paid_allowed&&state.estimate.credits>0)
      return {action:'complete',credits:state.estimate.credits,exact:state.estimate.exact,warning:short(state.estimate.credits),
        text:`Каталог у базі CarPot: ${pkg.nodes_loaded}/${pkg.nodes_total} вузлів. Можна дозавантажити решту — ${state.estimate.credits} кредитів.`};
    return none(`Заводський каталог з бази CarPot: ${pkg.parts} позицій${pkg.complete===false?`, ${pkg.nodes_loaded}/${pkg.nodes_total} вузлів`:''}. Нових платних запитів не буде.`);
  }
  if(state.saved.complete)return {action:'build',credits:0,exact:true,text:'Каталог запчастин уже збережено в базі CarPot. Його буде оброблено без нових запитів.'};
  if(!state.paid_allowed)return none(state.saved.nodes_loaded?'Каталог цього VIN у базі CarPot ще не завершено.':'');
  const credits=state.estimate.credits;
  return {action:'fetch',credits,exact:state.estimate.exact,warning:short(credits),
    text:state.estimate.exact?`Завантажити каталог запчастин і OEM з PartsBond: ${credits} кредитів.`:
      `Завантажити каталог запчастин і OEM з PartsBond: орієнтовно ${credits} кредитів (точну кількість буде видно після отримання структури каталогу).`};
}

/** A person compares the provider's balance before an unanswered request may be sent again. */
export function ReconcileForm({vin,onDone,disabled}:{vin:string;onDone:()=>void;disabled?:boolean}){
  const [charged,setCharged]=useState<boolean|null>(null);
  const [reason,setReason]=useState('');
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  return <form className="vin-reconcile" onSubmit={async e=>{
    e.preventDefault();
    if(charged===null||reason.trim().length<3)return;
    setBusy(true);setError('');
    try{await api('/vehicles/vin/partsbond/reconcile','POST',{vin,charged,reason:reason.trim()});onDone();}
    catch(err){setError((err as Error).message);}
    finally{setBusy(false);}
  }}>
    <p>Перевірте баланс у кабінеті PartsBond: чи списано кредит за запит без відповіді.</p>
    <label className="vin-confirm"><input type="radio" name="charged" checked={charged===false} onChange={()=>setCharged(false)} disabled={disabled||busy}/>Баланс не змінився</label>
    <label className="vin-confirm"><input type="radio" name="charged" checked={charged===true} onChange={()=>setCharged(true)} disabled={disabled||busy}/>Кредит списано</label>
    <label>Коментар<input value={reason} maxLength={300} onChange={e=>setReason(e.target.value)} disabled={disabled||busy} placeholder="Наприклад: баланс 1240 → 1240"/></label>
    {error&&<p role="alert">{error}</p>}
    <button type="submit" disabled={disabled||busy||charged===null||reason.trim().length<3}>{busy?'Зберігаємо…':'Підтвердити звірку'}</button>
  </form>;
}
