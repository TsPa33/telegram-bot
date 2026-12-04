import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const read=name=>fs.readFileSync(new URL('../src/'+name,import.meta.url),'utf8');
const view=read('PriceReference.tsx');
test('the reference is shown in stock, in the part card and in the plan',()=>{
 for(const file of ['CompactParts.tsx','MarketPricing.tsx','AssemblyTree.tsx'])assert.match(read(file),/<PriceReference value=/,file);
});
test('no price is a text, not a zero, and a person can still set the price',()=>{
 assert.match(view,/value\.recommended==null\)return .*Орієнтира немає.*Ціну можна встановити вручну/);
 assert.match(view,/preparing/);
});
test('the reference never writes a price and never names its source',()=>{
 assert.doesNotMatch(view,/api\(|fetch\(|selling_price|source|article|url/i);
 assert.doesNotMatch(read('AssemblyTree.tsx'),/Aleto/);
});
