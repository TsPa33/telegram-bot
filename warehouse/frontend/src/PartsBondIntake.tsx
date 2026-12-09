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
  package:{sha256:string;identity:{source?:string;source_modification_id?:number;name?:string;model?:string};parts:number;complete?:boolean|null;
    nodes_total?:number|null;nodes_loaded?:number|null}|null;
  estimate:{credits:number;exact:boolean;requests:number|null};
  budget?:{available_credits:number;budget_credits:number;reserved_credits:number;api_enabled:boolean;blocked_reason?:string|null;vin_cost?:number};
  vin_attempt?:{status:string;provider_code:number|null;provider_message:string|null;busy:boolean;can_retry:boolean};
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
  if(job.status==='ready')return {...before,catalogue:{state:'done',detail:nodes},oem:{state:'done',detail:job.package?.parts?`${job.package.parts} позицій, ${job.package.oem} OEM`:
    'каталог збережено; позиції без типу Master чекають зіставлення'}};
  if(job.status==='building')return {...before,catalogue:{state:'done',detail:nodes},oem:{state:'active'}};
  return {...before,catalogue:{state:stopped?'error':'active',detail:nodes||(stopped?'':'отримуємо структуру')}};
}

export const sleep=(ms:number)=>new Promise(resolve=>window.setTimeout(resolve,ms));

export async function readCatalogue(vin:string){
  return api<PartsBondState>('/vehicles/vin/partsbond/epc?vin='+encodeURIComponent(vin));
}

export type CataloguePlan={action:'none'|'build'|'fetch'|'complete';credits:number;exact:boolean;text:string;warning?:string};

/** What adding this VIN with the chosen modification would do with the shared factory catalogue. */
/** What adding this VIN would do with its shared factory catalogue. A TecDoc modification is optional: a package made from
 *  the VIN's own identity fits whatever is chosen; an older package reviewed for one directory modification fits only it. */
export function cataloguePlan(state:PartsBondState|null|undefined, modification?:number):CataloguePlan{
  const none=(text:string):CataloguePlan=>({action:'none',credits:0,exact:true,text});
  if(!state)return none('');
  const pkg=state.package;
  if(pkg&&modification&&pkg.identity.source!=='partsbond_vin'&&pkg.identity.source_modification_id!==modification)
    return none('Заводський каталог цього VIN збережено для іншої модифікації. Оберіть її або не обирайте модифікацію, щоб отримати запчастини та OEM з каталогу.');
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
