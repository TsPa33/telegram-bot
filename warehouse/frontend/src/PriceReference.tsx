import {money,type Row} from './api';
import './pricing.css';

const day=(value:string)=>new Date(value+'T12:00:00Z').toLocaleDateString('uk-UA',{timeZone:'Europe/Kyiv'});
const confidence:Record<string,string>={high:'висока',medium:'середня',low:'низька'};
const offers=(n:number)=>{
 const last=n%10,tens=n%100;
 return n+' '+(last===1&&tens!==11?'пропозиція':last>1&&last<5&&(tens<12||tens>14)?'пропозиції':'пропозицій');
};

/** Market reference of the stored price base. It is information; the selling price is always set by a person. */
export function PriceReference({value}:{value:Row}){
 if(value.status==='preparing')return <span className="ux1-muted" role="status">Готуємо орієнтир…</span>;
 if(value.recommended==null)return <><span className="ux1-no-price">Орієнтира немає</span><small>Ціну можна встановити вручну</small></>;
 return <div className="price-reference" data-confidence={value.confidence}>
  <span className="ux1-price-label">{value.label}</span>
  <strong>≈ {money(value.recommended,value.currency)}</strong>
  <small>{value.minimum===value.maximum?offers(value.offer_count):`${money(value.minimum,value.currency)} – ${money(value.maximum,value.currency)} · ${offers(value.offer_count)}`}</small>
  <small>Достовірність: {confidence[value.confidence]??'не визначено'} · {day(value.observed_to)}</small>
  {value.notes?.length>0&&<details className="ux1-price-examples"><summary>Деталі оцінки</summary><div>{value.notes.map((note:string)=><p key={note}>{note}</p>)}<small>Довідкова оцінка ринку, не ваша ціна продажу.</small></div></details>}
 </div>;
}
