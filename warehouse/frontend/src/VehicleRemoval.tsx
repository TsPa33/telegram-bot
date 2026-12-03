import {useContext,useEffect,useState} from 'react';
import {api,type Row} from './api';
import {Modal} from './components';
import {TeamIdentity,useCan} from './permissions';

// Two different actions: the owner takes the vehicle out of the garage and the history stays;
// staging additionally offers a complete purge of a test vehicle without finished sales.
export default function VehicleRemoval({vehicle,onClose,onDone}:{vehicle:Row;onClose:()=>void;onDone:(message:string)=>Promise<void>|void}){
 const owner=useContext(TeamIdentity)?.role==='DIRECTOR',purge=useCan()('vehicles.delete');
 const [view,setView]=useState<Row|null>(null),[confirmed,setConfirmed]=useState(false),[busy,setBusy]=useState(''),[error,setError]=useState('');
 const path=`/vehicles/${encodeURIComponent(vehicle.id)}`;
 useEffect(()=>{let active=true;if(owner)api<Row>(path+'/removal').then(v=>{if(active)setView(v);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[path,owner]);
 async function run(kind:string,action:()=>Promise<unknown>,message:string){
  setBusy(kind);setError('');
  try{await action();await onDone(message);}catch(e){setError((e as Error).message);setBusy('');}
 }
 const shipped=(view?.shipped_orders||[]) as number[],orders=(view?.orders||[]) as Row[];
 return <Modal title="Видалити автомобіль?" onClose={onClose} closeDisabled={!!busy}>
  <p><strong>{vehicle.manufacturer} {vehicle.model}</strong> · донор №{vehicle.number??vehicle.donor_id??'—'} · VIN {vehicle.vin||'не вказано'}</p>
  {owner&&!view&&!error&&<p role="status">Перевіряємо пов’язані записи…</p>}
  {view&&<>
   <p>Автомобіль зникне з активного гаража. Буде виконано:</p>
   <ul className="vehicle-removal-effects">
    <li>Залишок на складі: {view.stock_quantity} шт. у {view.stock_positions} позиціях буде списано.</li>
    <li>Резерви: {view.reserved_quantity} шт. буде знято.{orders.length>0&&<> Деталі цього авто буде вилучено із замовлень {orders.map(o=>'№'+o.number).join(', ')}; порожні замовлення скасуються.</>}</li>
    <li>Завершені продажі ({view.completed_sales}), виручка та історія операцій збережуться.</li>
    <li>План і картки деталей перейдуть в архів. VIN можна буде додати знову.</li>
   </ul>
   {shipped.length>0&&<p role="alert" className="error">Деталі вже відправлено покупцю: замовлення {shipped.map(n=>'№'+n).join(', ')}. Завершіть або скасуйте їх, потім повторіть видалення.</p>}
   <label className="vehicle-removal-confirm"><input type="checkbox" checked={confirmed} disabled={!!busy||shipped.length>0} onChange={e=>setConfirmed(e.target.checked)}/>Розумію наслідки й підтверджую списання залишку</label>
  </>}
  {purge&&<details className="vehicle-removal-purge"><summary>Повне очищення тестових даних</summary>
   <p>Автомобіль, деталі, план і фото буде стерто назавжди без історії. Недоступно, якщо є продажі, резерви або замовлення.</p>
   <button type="button" className="destructive" disabled={!!busy} onClick={()=>void run('purge',()=>api(path,'DELETE'),'Тестовий автомобіль видалено')}>{busy==='purge'?'Очищуємо…':'Стерти тестовий автомобіль'}</button>
  </details>}
  {error&&<div className="error" role="alert">{error}</div>}
  <div className="modal-actions">
   <button type="button" disabled={!!busy} onClick={onClose}>Скасувати</button>
   {owner&&<button type="button" className="destructive" disabled={!!busy||!view||!confirmed||shipped.length>0}
    onClick={()=>void run('remove',()=>api(path+'/removal','POST',{confirm:true}),'Автомобіль видалено з гаража. Історію продажів збережено')}>{busy==='remove'?'Видаляємо…':'Все одно видалити'}</button>}
  </div>
 </Modal>;
}
