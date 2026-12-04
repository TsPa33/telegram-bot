import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import ts from 'typescript';

const source=fs.readFileSync(new URL('../src/factoryCatalogueView.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
const {box,placement,plural,splitParts}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));

test('an unknown side or position is not shown',()=>{
 assert.equal(placement({side:'left',position:'front'}),'перед, ліва');
 assert.equal(placement({side:'unknown',position:'unknown'}),'');
});
test('other variants never mix with parts of this car',()=>{
 const {fitting,other}=splitParts(['condition_matched','conflict','marked','not_marked','unknown'].map(applicability=>({applicability})));
 assert.deepEqual(fitting.map(p=>p.applicability),['condition_matched','marked']);assert.equal(other.length,3);
});
test('hotspots follow the size of the picture and stay large enough to press',()=>{
 assert.deepEqual(box({x:.5,y:.25,w:.1,h:.1},1000,400),{x:500,y:100,width:100,height:40});
 assert.equal(box({x:0,y:0,w:0,h:0},1000,1000).width,18);
});
test('Ukrainian plural forms',()=>{
 assert.deepEqual([1,3,5,11,22].map(n=>plural(n,'деталь','деталі','деталей')),['1 деталь','3 деталі','5 деталей','11 деталей','22 деталі']);
});
test('the tab loads separately and an own photo keeps the first place',()=>{
 assert.match(fs.readFileSync(new URL('../src/pages/Vehicles.tsx',import.meta.url),'utf8'),/lazy\(\(\)=>import\("\.\.\/FactoryCatalogue"\)\)/);
 const photos=fs.readFileSync(new URL('../src/VehicleDonorPhotos.tsx',import.meta.url),'utf8');
 assert.ok(photos.indexOf('r1144-own-photo')<photos.indexOf('r1144-render')&&photos.indexOf('r1144-render')<photos.indexOf('<VehicleImage'));
});
