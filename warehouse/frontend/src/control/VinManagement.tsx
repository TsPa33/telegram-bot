import { useEffect, useState } from "react";
import { api, date, type Row } from "./api";
import "./vin-management.css";

const call = (action: string, args: Row, reason?: string) => api(`/vin-management/${action}`, "POST", {request_id: crypto.randomUUID(), args, ...(reason ? {reason} : {})});
const states: Record<string,string> = {saved:"Збережено",not_saved:"Не знайдено",pending:"Очікує звірки",success:"Запит успішний",refused:"Відмовлено",uncertain:"Результат не підтверджено",response_received:"Відповідь збережено"};
export default function VinManagement() {
  const [vin,setVin]=useState(""), [q,setQ]=useState(""), [history,setHistory]=useState<Row[]>([]), [settings,setSettings]=useState<Row>({}), [result,setResult]=useState<Row|null>(null), [busy,setBusy]=useState(false), [error,setError]=useState(""), [json,setJson]=useState(""), [confirm,setConfirm]=useState(false), [next,setNext]=useState<number|null>(null);
  const valid=/^[A-HJ-NPR-Z0-9]{17}$/.test(vin);
  async function load(search=q, offset=0) {
    const data=await call("list",{q:search,offset});setHistory(data.items);setSettings(data.settings);setNext(data.next_offset);
  }
  useEffect(()=>{load("").catch(e=>setError(e.message));},[]);
  async function run(action:string,args:Row,reason?:string) {
    setBusy(true);setError("");setConfirm(false);
    try {setResult(await call(action,args,reason));if(action==="import")setJson("");}
    catch(e){setError((e as Error).message);}
    finally {try{await load();}catch(e){setError(old=>old|| (e as Error).message);}setBusy(false);}
  }
  async function search(offset=0){setBusy(true);setError("");try{await load(q,offset);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  function importJson(){try{const body=JSON.parse(json);void run("import",{vin,body},"Імпорт збереженої відповіді PartsBond");}catch{setError("Некоректний JSON. Вставте оригінальну відповідь без Markdown.");}}
  return <section className="vin-management">
    <h1>Управління VIN-базою</h1>
    <p>Збережені заводські характеристики доступні клієнтам без платного запиту. Автомобілі не створюються.</p>
    <div className="vin-metrics">
      <div><span>Новий запит</span><strong>{settings.cost_credits??80} кредитів</strong><small>Орієнтовно $0,80</small></div>
      <div><span>Зарезервовано / бюджет</span><strong>{settings.reserved_credits??"—"} / {settings.budget_credits??"—"}</strong><small>Резерв, не фактичне списання</small></div>
      <div><span>Спроби сьогодні (UTC)</span><strong>{settings.daily_attempts??"—"} / {settings.daily_limit??"—"}</strong><small>Баланс провайдера не підключено</small></div>
    </div>
    <div className="cc-table-panel vin-panel"><label htmlFor="vin-input">VIN</label><input id="vin-input" value={vin} maxLength={17} onChange={e=>{setVin(e.target.value.trim().toUpperCase());setResult(null);setConfirm(false);}} disabled={busy} placeholder="17 символів"/>
      <div className="vin-actions"><button disabled={!valid||busy} onClick={()=>run("read",{vin})}>Перевірити локальну базу</button><button disabled={!valid||busy||!settings.live_enabled||result?.vin!==vin||result.status!=="not_saved"} onClick={()=>setConfirm(true)}>Розшифрувати та зберегти</button></div>
      {!settings.live_enabled && <p>{!settings.credentials_configured?"Перевірте облікові дані PartsBond.":Number(settings.reserved_credits)+Number(settings.cost_credits)>Number(settings.budget_credits)?"Вичерпано внутрішній бюджет.":Number(settings.daily_attempts)>=Number(settings.daily_limit)?"Вичерпано денний ліміт.":"Платні запити вимкнено."} Імпорт та пошук доступні.</p>}
      {settings.live_enabled && valid && !result && <p>Спочатку перевірте локальну базу.</p>}
      {result?.has_raw && ["uncertain","response_received"].includes(result.status) && <button disabled={busy} onClick={()=>run("reprocess",{vin},"Повторна обробка збереженої відповіді без оплати")}>Повторно обробити збережений JSON</button>}
      {confirm&&<div className="vin-confirm"><p>Новий запит до PartsBond: резерв 80 кредитів. Підтвердити?</p><button disabled={busy} onClick={()=>run("decode",{vin,confirmed:true},"Підтверджений власником запит PartsBond")}>Підтвердити платний запит</button> <button onClick={()=>setConfirm(false)}>Скасувати</button></div>}
      {busy&&<p role="status">Виконується операція…</p>}{error&&<p role="alert" className="vin-error">{error}</p>}
    </div>
    {result&&<div className="cc-table-panel vin-panel"><h2>{result.vin} — {states[result.status]||result.status}</h2>{result.source&&<p>Джерело: {result.source==="factory"?"Заводський каталог":result.source} · {result.characteristics??0} характеристик · {date(result.observed_at)}</p>}
      <dl className="vin-fields">{Object.entries(result.vehicle||{}).map(([k,v])=><div key={k}><dt>{({manufacturer:"Марка",model:"Модель",year:"Рік",engine_code:"Код двигуна",engine_displacement_l:"Об’єм двигуна",fuel_type:"Паливо",drive_type:"Привід",transmission:"КПП",transmission_code:"Код КПП",trim:"Комплектація",market:"Ринок",doors:"Кількість дверей",engine_power_kw:"Потужність, кВт",engine_power_hp:"Потужність, к.с.",transmission_speeds:"Кількість передач",body_class:"Тип кузова",engine:"Двигун"} as Row)[k]||k}</dt><dd>{String(v)}</dd></div>)}</dl>
      {!!result.details?.length&&<details><summary>Усі отримані характеристики ({result.details.length})</summary><div className="vin-scroll"><table><thead><tr><th>Поле / код</th><th>Значення</th><th>Оригінал</th><th>Джерело</th></tr></thead><tbody>{result.details.map((r:Row,i:number)=><tr key={i}><td>{r.label}{r.code&&r.code!==r.label?` (${r.code})`:""}</td><td>{r.value}</td><td>{r.original}</td><td>{r.source}</td></tr>)}</tbody></table></div></details>}
    </div>}
    <div className="cc-table-panel vin-panel"><h2>Імпорт JSON</h2><p>Без зовнішнього запиту. VIN у відповіді має збігатися з введеним VIN.</p><input type="file" accept=".json,.txt,.md" disabled={busy} onChange={async e=>{const f=e.target.files?.[0];if(f){if(f.size>900000){setError("Файл завеликий для цього маршруту");return;}try{setJson(await f.text());}catch{setError("Не вдалося прочитати файл");}}}}/><textarea aria-label="Відповідь PartsBond" value={json} onChange={e=>setJson(e.target.value)} rows={4} disabled={busy}/><button disabled={busy||!valid||!json.trim()} onClick={importJson}>Імпортувати та зберегти</button></div>
    <div className="cc-table-panel vin-panel"><h2>Історія VIN та спроб</h2><div className="vin-actions"><input aria-label="Пошук VIN" value={q} maxLength={17} onChange={e=>setQ(e.target.value.toUpperCase())}/><button disabled={busy} onClick={()=>search()}>Пошук</button></div><div className="vin-scroll"><table><thead><tr><th>VIN</th><th>Статус</th><th>Джерело</th><th>Характеристики</th><th>Резерв</th><th>Оператор</th><th>Дата</th></tr></thead><tbody>{history.map((r,i)=><tr key={`${r.vin}-${i}`}><td><button disabled={busy} onClick={()=>{setVin(r.vin);void run("read",{vin:r.vin});}}>{r.vin}</button></td><td>{states[r.status]||r.status}{r.provider_code!=null?` (${r.provider_code})`:""}</td><td>{r.source}</td><td>{r.characteristics}</td><td>{r.reserved_credits??"—"}</td><td>{r.actor_id??"—"}</td><td>{date(r.observed_at)}</td></tr>)}</tbody></table></div>{!history.length&&<p>Записів немає</p>}<button disabled={busy} onClick={()=>search(0)}>Перша сторінка</button>{next!==null&&<button disabled={busy} onClick={()=>search(next)}>Наступні 50</button>}</div>
  </section>;
}
