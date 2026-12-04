import type {Row} from './api';
// What the chosen modification states and the card has no field for, or had not received before this release.
// Two different values of one attribute prove nothing and are not shown.
// The names follow ATTRIBUTE_NAMES of vin_resolution_policy.py; a value in another unit is ignored.
const names={
 power:['power','powerkw','enginepower','enginepowerkw','потужністьквт'],
 displacement:['capacitycc','capacityccm','capacitytechnical','enginedisplacementcc','displacementcc','displacementccm','робочийобємсм3'],
};
const key=(value:unknown)=>String(value??'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
export function modificationFacts(vehicle:Row):{power?:string;displacement?:string}{
 const attributes=vehicle.dismantling_v3?.oracle_vehicle_identity?.source_attributes;
 if(!Array.isArray(attributes))return {};
 const read=(field:keyof typeof names,unit:RegExp)=>{
  const values=new Set(attributes.filter((a:Row)=>names[field].includes(key(a?.attribute_type)))
   .map((a:Row)=>/^(\d+(?:[.,]\d+)?)\s*(.*)$/.exec(String(a.display_value??'').normalize('NFKC').trim()))
   .filter(m=>m&&unit.test(m[2])).map(m=>Number(m![1].replace(',','.'))).filter(n=>n>0));
  return values.size===1?[...values][0]:null;
 };
 const power=read('power',/^(kw|квт)?$/i),cc=read('displacement',/^(cc|ccm|cm3|см3)?$/i);
 return {...(power?{power:`${power} кВт`}:{}),...(cc&&cc>=100?{displacement:(cc/1000).toFixed(1)}:{})};
}
