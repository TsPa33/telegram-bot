import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import ts from 'typescript';
const code=ts.transpileModule(await readFile(new URL('../src/modificationFacts.ts',import.meta.url),'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
const {modificationFacts}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
const car=rows=>({dismantling_v3:{oracle_vehicle_identity:{source_attributes:rows.map(([attribute_type,display_value])=>({attribute_type,display_value}))}}});
test('known power and volume of the chosen modification are read',()=>{
 assert.deepEqual(modificationFacts(car([['Fuel Type','Diesel'],['Capacity_Technical','1910'],['Power (kW)','88'],['PowerPS','120']])),{power:'88 кВт',displacement:'1.9'});
 assert.deepEqual(modificationFacts(car([['Power','88 kW'],['Displacement (ccm)','1 910']])),{power:'88 кВт'});
});
test('missing, contradictory or foreign values are never shown',()=>{
 for(const vehicle of [{},{dismantling_v3:{}},car([]),car([['Power (kW)','88'],['Power (kW)','103']]),car([['Power','120 hp'],['Capacity (cc)','1.9']])])assert.deepEqual(modificationFacts(vehicle),{});
});
