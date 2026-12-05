import {ScrollText} from 'lucide-react';
import type {Row} from './api';

export const FACTORY_SOURCE='Заводський каталог за VIN';
const named:[string,string][]=[['trim','Комплектація'],['engine_code','Код двигуна'],['engine_power_kw','Потужність, кВт'],['transmission_code','Код КПП'],['doors','Кількість дверей'],['market','Ринок']];

/** Factory characteristics saved with the VIN answer. Values the factory did not state are absent, not guessed. */
export default function VehicleFactoryData({vehicle}:{vehicle:Row}){
 const details=vehicle.vin_details;
 const stated:Row|undefined=details?.factory?.vehicle||(details?.source===FACTORY_SOURCE?details.decoded:undefined);
 if(!stated)return null;
 const extra=Object.entries((details.additional||{}) as Record<string,Row>).filter(([,item])=>item?.source===FACTORY_SOURCE);
 const facts=[...named.filter(([key])=>stated[key]).map(([key,label])=>[key,label,String(stated[key])]),
  ...extra.filter(([key])=>!/^factory_(equipment|not_installed)/.test(key)).map(([key,item])=>[key,item.label,String(item.value)])];
 const groups=extra.filter(([key])=>/^factory_(equipment|not_installed)/.test(key));
 if(!facts.length&&!groups.length)return null;
 return <section className="r1144-panel vehicle-factory" aria-label="Заводські дані за VIN">
  <h2><ScrollText size={19}/> Заводські дані за VIN</h2>
  <dl className="vehicle-factory-facts">{facts.map(([key,label,value])=><div key={key}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
  {groups.length>0&&<div className="vehicle-factory-groups">{groups.map(([key,item])=><details key={key} open={key!=='factory_not_installed'}>
   <summary>{item.label.replace(/^Комплектація: /,'')}</summary>
   <ul>{String(item.value).split('; ').map(line=><li key={line}>{line}</li>)}</ul>
  </details>)}</div>}
  <p className="r1144-help">Комплектація на момент випуску. Фактичний стан авто перевіряйте під час огляду.</p>
 </section>;
}
