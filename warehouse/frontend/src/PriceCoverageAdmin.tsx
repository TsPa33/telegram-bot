import {useEffect,useState} from 'react';
import {api,type Row} from './api';
const base='/catalogue/admin/audit/price-coverage';
const labels:Record<string,string>={A:'Рекомендований орієнтир',B:'Точний збіг, мало пропозицій',C:'Схожі пропозиції',D:'Без ціни'};
export default function PriceCoverageAdmin(){
 const [enabled,setEnabled]=useState(false),[donors,setDonors]=useState<Row[]>([]),[vehicle,setVehicle]=useState(''),[result,setResult]=useState<Row|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[filter,setFilter]=useState('');
 useEffect(()=>{let active=true;api(base+'/access').then(r=>{if(active&&r.enabled){setEnabled(true);return api(base+'/donors').then(d=>{if(active)setDonors(d.items);});}}).catch(e=>{if(active)setError(String(e.message||e));});return()=>{active=false;};},[]);
 async function run(){if(!vehicle||busy)return;setBusy(true);setError('');setResult(null);setFilter('');try{setResult(await api(base+'/'+encodeURIComponent(vehicle)));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 if(!enabled)return null;
 return <details className="panel padded"><summary>Аудит покриття цін · інструмент розробника</summary>
 <p>Перевірка активних складських позицій вибраного донора. Склад та власні ціни не змінюються.</p>
 <label>Автомобіль<select value={vehicle} disabled={busy} onChange={e=>{setVehicle(e.target.value);setResult(null);}}><option value="">Виберіть автомобіль</option>{donors.map(d=><option key={d.id} value={d.id}>№{d.number} · {d.manufacturer} {d.model} · {d.year||'—'}</option>)}</select></label>
 <button type="button" className="primary" disabled={!vehicle||busy} onClick={()=>void run()}>{busy?'Виконуємо аудит…':'Провести аудит'}</button>
 {busy&&<progress aria-label="Аудит покриття цін"/>}{error&&<p role="alert">{error}</p>}
 {result&&<><p>Донор №{result.number} · {new Date(result.generated_at).toLocaleString('uk-UA')}</p>
 {result.truncated&&<p role="alert">Частину джерельної вибірки обмежено. Покриття є неповним.</p>}
 <dl className="pa-result-counts">{[['Активні позиції',result.total],['З OEM',result.with_oem],['З артикулами',result.with_article],['З власною ціною',result.with_own_price],['Неуточнені категорії',result.category_unresolved],['Точне покриття, %',result.exact_percent],['Інформаційне покриття, %',result.coverage_percent],['Рекомендовані ціни, %',result.recommended_percent]].map(([k,v])=><div key={String(k)}><dt>{k}</dt><dd>{v??'—'}</dd></div>)}</dl>
 <div className="pricing-actions"><button onClick={()=>setFilter('')} aria-pressed={!filter}>Усі ({result.total})</button>{Object.entries(labels).map(([k,label])=><button key={k} aria-pressed={filter===k} onClick={()=>setFilter(k)}>{label} ({result.levels[k]})</button>)}</div>
 <h3>Причини неповного покриття</h3><p>Одна позиція може мати кілька причин.</p>
 <ul>{Object.entries(result.reasons).map(([k,v])=><li key={k}>{k}: {String(v)}</li>)}</ul>
 <div className="table-wrap"><table><thead><tr><th>Запчастина</th><th>OEM</th><th>Артикул</th><th>Категорія</th><th>Результат</th><th>Пропозиції</th><th>Причини</th></tr></thead><tbody>{result.items.filter((r:Row)=>!filter||r.level===filter).map((r:Row)=><tr key={r.id}><td>{r.name}</td><td>{r.oem||'—'}</td><td>{r.article||'—'}</td><td>{r.category||'—'}</td><td>{labels[r.level]}</td><td>{r.offer_count}</td><td>{r.reasons.join(', ')}</td></tr>)}</tbody></table></div>
 </>}
 </details>;
}
