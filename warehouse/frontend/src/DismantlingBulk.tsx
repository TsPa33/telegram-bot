import {useEffect,useRef,useState,type ReactNode} from 'react';
import {api,type Row} from './api';
import {useCan} from './permissions';
import './operation-progress.css';
import type {QuickScope} from './quickDismantling';
import {bulkStorageKey,restoreBulk,newIntent,runBatches,eligibleFor,blockedReasons,selectionState,lineQuantityValid,partsCount,receiptBlockers,receiptLine,type BulkIntent} from './bulkDismantling';
export function SelectionCheck({ids,selected,label,disabled,onToggle}:{ids:string[];selected:Set<string>;label:string;disabled:boolean;onToggle:(checked:boolean)=>void}){
 const ref=useRef<HTMLInputElement>(null),state=selectionState(ids,selected);
 useEffect(()=>{if(ref.current)ref.current.indeterminate=state.mixed;});
 return <input ref={ref} type="checkbox" aria-label={label} aria-checked={state.mixed?'mixed':state.checked} checked={state.checked} disabled={disabled||!ids.length} onChange={e=>onToggle(e.target.checked)}/>;
}
export function usePlanBulk({path,scope,onLoad,onSelection,onComplete}:{path:string;scope:QuickScope;onLoad:()=>Promise<Row>;onSelection:(ids:string[])=>void;onComplete:()=>void}){
 const [intent,setIntent]=useState<BulkIntent|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[outcome,setOutcome]=useState<Row|null>(null),[warning,setWarning]=useState('');
 const ref=useRef<BulkIntent|null>(null),running=useRef(false),mounted=useRef(true),key=bulkStorageKey(scope),liveKey=useRef(key);liveKey.current=key;
 useEffect(()=>{mounted.current=true;try{const r=restoreBulk(sessionStorage.getItem(key),scope);ref.current=r;setIntent(r);}catch{setWarning('Сховище браузера недоступне; не закривайте сторінку під час надходження.');}return()=>{mounted.current=false;};},[key]);
 function store(value:BulkIntent){ref.current=value;try{sessionStorage.setItem(key,JSON.stringify(value));}catch{if(mounted.current)setWarning('Прогрес доступний лише до закриття сторінки: сховище браузера переповнене.');}if(mounted.current&&liveKey.current===key)setIntent({...value});}
 function clear(){ref.current=null;setIntent(null);try{sessionStorage.removeItem(key);}catch{}}
 async function run(value:BulkIntent){if(running.current)return;running.current=true;setBusy(true);setError('');store(value);const active=()=>mounted.current&&liveKey.current===key;
  try{const result=await runBatches(value,{checkpoint:store,preview:async(ids,action)=>{if(!active())throw Error('Сесію змінено; дію зупинено.');return api(path+'/bulk/preview','POST',{ids,action,...(action==='receipt'&&ids.some(id=>value.lines[id]?.confirm_physical)?{confirm_physical:true}:{})});},post:async payload=>{if(!active())throw Error('Сесію змінено; дію зупинено.');return api(path+'/bulk','POST',payload);}});
   if(active()){clear();setOutcome({...result,action:value.action,blocked:[...(value.preBlocked||[]),...value.results.flatMap(r=>r.blocked)]});onSelection([]);onComplete();await onLoad();}
  }catch(e){if(active()){setError(e instanceof TypeError?'З’єднання перервано. Прогрес збережено; продовжте надходження без повторення виконаних дій.':((e as Error).message.includes('між порціями')?'План змінився. Виконані дії збережено; перевірте решту деталей.':(e as Error).message));await onLoad().catch(()=>{});}}
  finally{running.current=false;if(active())setBusy(false);}
 }
 function start(action:string,ids:string[],etag:string,reason='',lines:Record<string,Row>={},preBlocked:Row[]=[]){return run(newIntent(scope,action,ids,etag,reason,lines,preBlocked));}
 function resume(){if(ref.current)return run(ref.current);}
 async function stop(){const r=ref.current;if(!r||r.pending)return;onSelection(r.ids.slice(r.cursor));clear();onComplete();await onLoad();}
 return {intent,busy,error,outcome,warning,start,resume,stop,resetFeedback:()=>{setOutcome(null);setError('');}};
}
export type BulkController=ReturnType<typeof usePlanBulk>;
export function OperationProgress({label,done,total,active=true,children}:{label:string;done?:number;total?:number;active?:boolean;children?:ReactNode}){
 const known=typeof total==='number'&&total>0&&typeof done==='number';
 const percent=known?Math.floor(100*Math.min(total,Math.max(0,done))/total):0;
 return <div className={'wh-operation-progress'+(active?' is-running':' is-paused')}>
  <div className="wh-operation-title" role="status" aria-live="polite">{active&&<span className="wh-operation-spinner" aria-hidden="true"/>}<strong>{label}</strong>{known&&<b>{percent}%</b>}</div>
  <div className={'wh-operation-track'+(known?'':' is-indeterminate')} role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={known?total:100} aria-valuenow={known?done:undefined} aria-valuetext={known?`${done} із ${total} позицій оброблено`:undefined}><span style={known?{width:`${percent}%`}:undefined}/></div>
  {children}
 </div>;
}
export function BulkStatus({bulk}:{bulk:BulkController}){
 const intent=bulk.intent;
 const updated=intent?.results.reduce((n,r)=>n+Number(r.updated||0),0)??0;
 const skipped=intent?.results.reduce((n,r)=>n+Number(r.skipped||0),0)??0;
 return <div className="managed-bulk-status">{bulk.error&&<p role="alert">{bulk.error}</p>}{bulk.warning&&<p role="status">{bulk.warning}</p>}
 {bulk.busy&&!intent&&<OperationProgress label="Оновлюємо список після збереження…"/>}
 {bulk.outcome&&<><p role="status" className="wh-operation-complete">{bulk.outcome.action==='receipt'?'Додано на склад':'Оновлено'}: {partsCount(bulk.outcome.updated)}.{bulk.outcome.skipped>0&&<> Не додано: {bulk.outcome.skipped}.</>}</p>{bulk.outcome.action==='receipt'&&<a href="/inventory">Відкрити склад</a>}{bulk.outcome.skipped>0&&<details><summary>Причини пропуску</summary>{Object.entries(blockedReasons(bulk.outcome.blocked.map((r:Row)=>({eligibility:{blocked:r.reason}})),'blocked')).map(([reason,n])=><p key={reason}>{reason}: {n}</p>)}</details>}</>}
 {intent&&<OperationProgress label={bulk.busy?(intent.action==='receipt'?(intent.cursor===0&&!intent.pending?'Перевіряємо деталі…':'Додаємо деталі на склад…'):'Виконуємо масову дію…'):'Операцію призупинено'} done={intent.cursor} total={intent.ids.length} active={bulk.busy}>
   <div className="wh-operation-counts"><span>Оброблено: <b>{intent.cursor} / {intent.ids.length}</b></span><span>{intent.action==='receipt'?'Додано':'Оновлено'}: <b>{updated}</b></span><span>Пропущено: <b>{skipped}</b></span></div>
   <p className="wh-operation-hint">{bulk.busy?'Дані зберігаються порціями. Не закривайте сторінку до завершення.':intent.pending?'Останній пакет потребує перевірки. Продовжіть операцію, щоб отримати його результат без повторного додавання.':'Підтверджені результати збережено. Можна продовжити або переглянути решту.'}</p>
   {!bulk.busy&&<div className="wh-operation-actions"><button onClick={()=>bulk.resume()}>{intent.action==='receipt'?'Продовжити надходження':'Продовжити дію'}</button>{!intent.pending&&<button className="secondary" onClick={()=>bulk.stop()}>Завершити й переглянути решту</button>}</div>}
 </OperationProgress>}</div>;
}
const labels:Record<string,string>={present:'Позначити наявними',absent:'Позначити відсутніми',exclude:'Виключити',dismantled:'Демонтовано',receipt:'Додати на склад',restore:'Повернути'};
export function BulkActionBar({items,disabled,onAction,onReceipt,onClear,onHeight,selection}:{items:Row[];disabled:boolean;onAction:(action:string,reason:string)=>void;onReceipt:()=>void;onClear:()=>void;onHeight:(n:number)=>void;selection?:ReactNode}){
 const ref=useRef<HTMLDivElement>(null),[reason,setReason]=useState(''),[pending,setPending]=useState(''),can=useCan();
 useEffect(()=>{const el=ref.current;if(!el)return;const observer=new ResizeObserver(()=>onHeight(el.getBoundingClientRect().height));observer.observe(el);return()=>{observer.disconnect();onHeight(0);};},[items.length,onHeight]);
 return <div className="managed-bulk-bar dv2-bulk" ref={ref} aria-label="Масові дії">{selection}<strong>Вибрано: {items.length}</strong><button className="primary" disabled={disabled||!can('inventory.create')||!can('inventory.adjust_quantity')} title={disabled?'Зачекайте завершення поточної дії':!can('inventory.create')||!can('inventory.adjust_quantity')?'Немає права додавати деталі на склад. Зверніться до директора':undefined} onClick={onReceipt}>Додати вибрані на склад</button>{['present','absent','exclude'].map(action=><button className="dv2-extra-action" key={action} disabled={disabled||!eligibleFor(items,action).length} onClick={()=>{if(action==='present')onAction(action,'');else{setPending(action);setReason('')}}}>{labels[action]}</button>)}<button disabled={disabled} onClick={onClear}>Зняти вибір</button><details><summary>Ще</summary>{['present','absent','exclude'].map(action=><button className="dv2-mobile-action" key={action} disabled={disabled||!eligibleFor(items,action).length} onClick={()=>{if(action==='present')onAction(action,'');else{setPending(action);setReason('')}}}>{labels[action]}</button>)}{['dismantled','restore'].map(action=><button key={action} disabled={disabled||!eligibleFor(items,action).length} onClick={()=>onAction(action,'')}>{labels[action]}</button>)}</details>{pending&&<div className="dv2-reason"><label>Причина<input aria-label="Причина масового рішення" value={reason} onChange={e=>setReason(e.target.value)}/></label><button disabled={disabled||reason.trim().length<3} onClick={()=>{onAction(pending,reason);setPending('')}}>Підтвердити</button><button onClick={()=>setPending('')}>Скасувати</button></div>}</div>;
}
export async function receiptPreview(path:string,ids:string[]){let etag='',parts:Row[]=[];
 for(let offset=0;offset<ids.length;offset+=1000){const p=await api(path+'/bulk/preview','POST',{ids:ids.slice(offset,offset+1000),action:'receipt',confirm_physical:true});if(etag&&etag!==p.etag)throw Error('Список змінився під час перевірки. Відкрийте надходження знову.');etag=p.etag;parts.push(p);}
 return {etag,selected:ids.length,eligible_ids:parts.flatMap(p=>p.eligible_ids),items:parts.flatMap(p=>p.items),blocked:parts.flatMap(p=>p.blocked),confirmed:parts.reduce((n,p)=>n+p.confirmed,0),dismantled:parts.reduce((n,p)=>n+p.dismantled,0),received:parts.reduce((n,p)=>n+p.received,0)};
}
export function GuidedReceipt({path,ids,bulk,onBack,quantities}:{path:string;ids:string[];bulk:BulkController;onBack:()=>void;quantities?:Record<string,number>}){
 const [report,setReport]=useState<Row|null>(null),[lines,setLines]=useState<Record<string,Row>>({}),[selected,setSelected]=useState<string[]>([]),[error,setError]=useState(''),[groupQuantity,setGroupQuantity]=useState('1'),[groupCondition,setGroupCondition]=useState('used');const can=useCan();
 const frozen=useRef([...ids]);useEffect(()=>{let active=true;receiptPreview(path,frozen.current).then(r=>{if(!active)return;setReport(r);setSelected(r.eligible_ids);setLines(Object.fromEntries(r.items.filter((i:Row)=>!i.reason).map((i:Row)=>[i.id,receiptLine(i,quantities?.[i.id],can('parts.inspect'))])));}).catch(e=>{if(active)setError(e.message)});return()=>{active=false}},[path]);
 const disabled=bulk.busy||!!bulk.intent;
 function edit(id:string,patch:Row){setLines(r=>({...r,[id]:{...r[id],...patch}}))}
 function editMany(ids:string[],patch:Row){setLines(r=>({...r,...Object.fromEntries(ids.map(id=>[id,{...r[id],...patch}]))}))}
 const quantity=Number(groupQuantity),quantityReady=groupQuantity!==''&&lineQuantityValid({quantity}),available=(report?.items||[]).filter((i:Row)=>!i.reason);
 const names=Object.fromEntries((report?.items||[]).map((i:Row)=>[i.id,[i.name,i.position].filter(Boolean).join(' ')])),blockers=report?receiptBlockers(selected,lines,names):[];
 return <section className="managed-receipt" aria-label="Керування складом"><h3>Додавання запчастин на склад</h3><BulkStatus bulk={bulk}/>{error&&<p role="alert">{error}</p>}{!report&&!error&&!bulk.intent&&<OperationProgress label="Перевіряємо вибрані деталі…"/>}
 {report&&<><div className="dv2-summary" hidden={disabled}><span>Вибрано: <b>{report.selected}</b></span><span>Можна додати на склад: <b>{selected.length}</b></span>{report.received>0&&<span>Уже на складі: {report.received}</span>}</div>
 {!disabled&&report.blocked.length>0&&<details open={!report.eligible_ids.length}><summary>Не буде додано: {report.blocked.length} — причини</summary>{Object.entries(blockedReasons(report.blocked.map((r:Row)=>({eligibility:{receipt:r.reason}})),'receipt')).map(([reason,n])=><p key={reason}>{reason}: {n}</p>)}</details>}
 {!report.eligible_ids.length&&!disabled&&<p role="status">{report.received===report.selected?'Усі вибрані деталі вже на складі.':'Зараз жодну вибрану позицію не можна додати. Причини вказано вище.'}</p>}
 {report.eligible_ids.length>0&&!disabled&&<>{available.length>1&&<fieldset className="dv2-receipt-group"><legend>Для всіх вибраних</legend>
  <label>Кількість кожної деталі<input aria-label="Кількість для групи" type="number" inputMode="numeric" min={1} max={1000000} value={groupQuantity} onChange={e=>setGroupQuantity(e.target.value)}/></label>
  <button type="button" className="secondary" disabled={!quantityReady||!selected.length} onClick={()=>editMany(selected,{quantity})}>Установити для всіх ({selected.length})</button>
  {can('parts.inspect')&&<label>Стан<select aria-label="Стан для групи" value={groupCondition} onChange={e=>{setGroupCondition(e.target.value);editMany(selected,{condition:e.target.value})}}><option value="used">Вживана</option><option value="damaged">Пошкоджена</option><option value="new">Нова</option><option value="refurbished">Відновлена</option></select></label>}
 </fieldset>}
 <details className="dv2-receipt-list" open={available.length<=10||undefined}><summary>Переглянути деталі та уточнити винятки ({selected.length})</summary>{available.map((i:Row)=><div className="dv2-receipt-line" key={i.id}><label><input type="checkbox" checked={selected.includes(i.id)} disabled={disabled} onChange={e=>setSelected(v=>e.target.checked?[...v,i.id]:v.filter(id=>id!==i.id))}/>{i.name} {i.position}</label><label>Кількість<input aria-label={'Кількість '+i.name+' '+i.position} type="number" min={1} max={1000000} disabled={disabled||!selected.includes(i.id)} value={lines[i.id]?.quantity??''} onChange={e=>edit(i.id,{quantity:e.target.value===''?null:Number(e.target.value)})}/></label>{can('parts.inspect')&&<label>Стан<select aria-label={'Стан '+i.name+' '+i.position} disabled={disabled||!selected.includes(i.id)} value={lines[i.id]?.condition||'used'} onChange={e=>edit(i.id,{condition:e.target.value})}><option value="used">Вживана</option><option value="damaged">Пошкоджена</option><option value="new">Нова</option><option value="refurbished">Відновлена</option></select></label>}</div>)}</details>
 {blockers.length>0&&<div className="dv2-receipt-blockers" id="receipt-blockers" role="status"><strong>Щоб додати деталі:</strong><ul>{blockers.map(reason=><li key={reason}>{reason}</li>)}</ul></div>}
 <p className="dv2-physical-confirm" id="receipt-statement">Натискаючи кнопку, ви підтверджуєте, що {selected.length===1?'деталь є в наявності й демонтована':'вибрані деталі є в наявності й демонтовані'}, а кількість правильна. До підтвердження залишок не змінюється. Ціну й OEM можна додати пізніше.</p>
 <button className="primary" aria-describedby={blockers.length?'receipt-blockers':'receipt-statement'} disabled={disabled||blockers.length>0} onClick={()=>{const payload=Object.fromEntries(selected.map(id=>[id,{...lines[id],confirm_physical:true}]));void bulk.start('receipt',selected,report.etag,'',payload,report.blocked)}}>Додати {partsCount(selected.length)} на склад</button></>}
 </>}
 {bulk.busy&&<button className="primary wh-operation-button" disabled aria-busy="true"><span className="wh-operation-spinner" aria-hidden="true"/>Додаємо на склад…</button>}
 {!disabled&&<button className="secondary" onClick={onBack}>Повернутися до деталей</button>}</section>;
}
