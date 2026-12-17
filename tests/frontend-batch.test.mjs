import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
const source = readFileSync(new URL('../frontend/app.js', import.meta.url), 'utf8');
function harness() {
  const handlers = {};
  const status = {};
  const input = {addEventListener(n,fn){handlers[n]=fn;}};
  const zone = {addEventListener(){},classList:{add(){},remove(){}}};
  const calls = [];
  const context = {document:{getElementById(id){return {'drop-zone':zone,'file-input':input,status}[id];},createElement(){return {click(){},remove(){}};},body:{appendChild(){}}},window:{addEventListener(){}},FormData:class{append(k,v){this.file=v;}},URL:{createObjectURL(){return 'blob:test';},revokeObjectURL(){}},fetch:async (url,opts)=>{calls.push(opts.body.file.name);return {ok:true,blob:async()=>new Blob(['%PDF-test'])};}};
  vm.runInNewContext(source.replace(/\}\)\(\);\s*$/, 'globalThis.batch = uploadBatch;})();'),context);
  return {batch:context.batch,calls,status,input};
}
test('batch converts valid files in order and reports invalid files',async()=>{
  const h=harness();
  await h.batch([{name:'a.docx',size:1},{name:'bad.exe',size:1},{name:'b.txt',size:1}]);
  assert.deepEqual(h.calls,['a.docx','b.txt']);
  assert.match(h.status.innerHTML,/2 of 3/);
  assert.match(h.status.innerHTML,/bad.exe/);
});
test('oversized batch makes no requests',async()=>{
  const h=harness();
  await h.batch(Array.from({length:11},()=>({name:'a.txt',size:1})));
  assert.equal(h.calls.length,0);
  assert.match(h.status.innerHTML,/at most 10/);
});

test('active batch locks picker and rejects overlapping requests',async()=>{
  const h=harness();
  const pending=h.batch([{name:'a.txt',size:1},{name:'b.txt',size:1}]);
  assert.equal(h.input.disabled,true);
  await h.batch([{name:'unexpected.txt',size:1}]);
  await pending;
  assert.deepEqual(h.calls,['a.txt','b.txt']);
  assert.equal(h.input.disabled,false);
  assert.doesNotMatch(h.status.innerHTML,/id="retry"|id="convert-another"/);
});
