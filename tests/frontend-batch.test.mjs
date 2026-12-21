import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
const source = readFileSync(new URL('../frontend/app.js', import.meta.url), 'utf8');
function harness(responses = {}, hooks = {}) {
  const handlers = {};
  const status = {};
  const input = {addEventListener(n,fn){handlers[n]=fn;}};
  const zone = {addEventListener(){},classList:{add(){},remove(){}}};
  const calls = [], downloads = [], buttons = {};
  const context = {document:{getElementById(id){if (id === 'drop-zone' || id === 'file-input' || id === 'status') return {'drop-zone':zone,'file-input':input,status}[id]; return buttons[id] || (buttons[id] = {disabled:false,textContent:'',handler:null,addEventListener(name,fn){if(name==='click') this.handler=fn;},click(){if(this.handler) this.handler();}});},createElement(){return {click(){downloads.push(this.download)},remove(){}};},body:{appendChild(){}}},window:{addEventListener(){}},FormData:class{append(k,v){this.file=v;}},URL:{createObjectURL(){return 'blob:test';},revokeObjectURL(){}},fetch:async (url,opts)=>{calls.push(opts.body.file.name);if(hooks.fetch)return hooks.fetch(opts.body.file.name);return {ok:true,blob:async()=>new Blob([responses[opts.body.file.name] ?? '%PDF-test\n%%EOF\n'])};}};
  vm.runInNewContext(source.replace(/\}\)\(\);\s*$/, 'globalThis.batch = uploadBatch;})();'),context);
  return {batch:context.batch,calls,status,input,downloads,buttons};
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


test('truncated PDF response is not downloaded and batch continues',async()=>{
  const h=harness({'truncated.txt':'%PDF-test'});
  await h.batch([{name:'truncated.txt',size:1},{name:'valid.txt',size:1}]);
  assert.deepEqual(h.calls,['truncated.txt','valid.txt']);
  assert.deepEqual(h.downloads,['valid.pdf']);
  assert.match(h.status.innerHTML,/1 of 2/);
  assert.match(h.status.innerHTML,/truncated.txt/);
});


test('batch gives matching basenames distinct PDF download names',async()=>{
  const h=harness();
  await h.batch(['report.docx','Report.txt','report (2).odt','report.rtf'].map(name=>({name,size:1})));
  assert.deepEqual(h.downloads,['report.pdf','Report (2).pdf','report (2) (2).pdf','report (3).pdf']);
  assert.match(h.status.innerHTML,/4 of 4/);
});

test('batch cancellation finishes current file and skips the remaining queue',async()=>{
  let finish;
  const h=harness({}, {fetch:()=>new Promise(resolve=>{finish=()=>resolve({ok:true,blob:async()=>new Blob(['%PDF-test\\n%%EOF\\n'])});})});
  const pending=h.batch([{name:'one.txt',size:1},{name:'two.txt',size:1},{name:'three.txt',size:1}]);
  await Promise.resolve();
  h.buttons['cancel-batch'].click();
  finish();
  await pending;
  assert.deepEqual(h.calls,['one.txt']);
  assert.match(h.status.innerHTML,/Stopped after current file/);
  assert.match(h.status.innerHTML,/2 remaining file/);
});

test('failed batch files can be retried separately',async()=>{
  let fail=true;
  const h=harness({}, {fetch:async(name)=>{
    if(name==='retry.txt' && fail) return {ok:false,status:503,json:async()=>({detail:'Busy'})};
    return {ok:true,blob:async()=>new Blob(['%PDF-test\\n%%EOF\\n'])};
  }});
  await h.batch([{name:'retry.txt',size:1},{name:'good.txt',size:1}]);
  assert.match(h.status.innerHTML,/1 of 2/);
  assert.match(h.status.innerHTML,/retry.txt/);
  fail=false;
  h.buttons['retry-failed'].click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(h.calls,['retry.txt','good.txt','retry.txt']);
  assert.match(h.status.innerHTML,/1 of 1/);
});
