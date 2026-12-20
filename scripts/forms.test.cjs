const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

function harness(){
  let now=0,revision=1,value='server',renewDenied=false;
  const events=[],intervals=[],submit={dataset:{action:'submit'}};
  let attachments=0;
  const input={value:'',disabled:true,addEventListener(){},focus(){},checkValidity:()=>true};
  const elements={'.cell-value':input};
  for(const name of ['.cell-save','.cell-release','.cell-acquire','.cell-state'])elements[name]={hidden:false,disabled:false};
  const section={dataset:{key:'purpose'},querySelector:key=>elements[key]};
  const root={dataset:{base:'/forms/example/'},querySelectorAll:()=>[section],querySelector:()=>section};
  const notice={textContent:''},list={replaceChildren(){},append(){}};
  const document={getElementById:id=>({'form-workspace':root,'form-notice':notice,'approval-steps':list}[id]||{}),querySelector:()=>({value:'csrf'}),querySelectorAll:()=>[submit],createElement:()=>({})};
  const fetch=async(url,options)=>{
    if(!options?.body)return {ok:true,json:async()=>({revision,status:'draft',can_edit:true,attachment_count:attachments,cells:[{key:'purpose',value,revision,can_edit:true,visible:true}],approvals:[]})};
    const body=JSON.parse(options.body);events.push(body);
    const denied=body.action==='renew'&&renewDenied;
    if(body.action==='save'){value=body.value;revision++;}
    return {ok:!denied,json:async()=>denied?{error:'revoked'}:{token:'lease',revision,value}};
  };
  vm.runInNewContext(fs.readFileSync('static/forms.js','utf8'),{document,fetch,crypto:{randomUUID:()=> 'client'},Date:{now:()=>now},setInterval:(fn,ms)=>intervals.push({fn,ms}),window:{addEventListener(){}},confirm:()=>true,Map,Set,Math,Error});
  return {input,elements,notice,events,intervals,submit,addFile:()=>attachments++,setTime:x=>now=x,denyRenew:()=>renewDenied=true,serverValue:x=>value=x};
}

test('new remote attachment requires refreshing the reader before submission',async()=>{
  const h=harness();await new Promise(setImmediate);
  assert.equal(h.submit.disabled,false);
  h.addFile();
  await h.intervals.find(x=>x.ms===4000).fn();
  assert.equal(h.submit.disabled,true);
  assert.match(h.notice.textContent,/附件已更新/);
});

test('idle disconnect preserves unsaved content through polling and explicit re-entry',async()=>{
  const h=harness();await new Promise(setImmediate);
  await h.elements['.cell-acquire'].onclick();h.input.value='unsaved work';
  h.setTime(31*60000);await h.intervals.find(x=>x.ms===30000).fn();
  h.serverValue('someone else saved');await h.intervals.find(x=>x.ms===4000).fn();
  assert.equal(h.input.value,'unsaved work');assert.equal(h.input.disabled,true);
  assert.equal(h.elements['.cell-acquire'].hidden,false);assert.equal(h.elements['.cell-save'].hidden,true);
  await h.elements['.cell-acquire'].onclick();assert.equal(h.input.value,'unsaved work');assert.equal(h.input.disabled,false);
  await h.elements['.cell-save'].onclick();assert.equal(h.events.at(-1).value,'unsaved work');
});

test('revoked renewal retains local text and offers reacquisition',async()=>{
  const h=harness();await new Promise(setImmediate);
  await h.elements['.cell-acquire'].onclick();h.input.value='retain after revoke';h.denyRenew();
  await h.intervals.find(x=>x.ms===30000).fn();await h.intervals.find(x=>x.ms===4000).fn();
  assert.equal(h.input.value,'retain after revoke');assert.equal(h.input.disabled,true);
  assert.match(h.notice.textContent,/重新取得/);
});

test('multiple choices round trip with Notes list separators',async()=>{
  const h=harness();
  const boxes=['A','B','C'].map(value=>({value,checked:false}));
  h.input.tagName='FIELDSET';
  h.input.querySelectorAll=query=>query===':checked'?boxes.filter(b=>b.checked):boxes;
  h.serverValue('A\nC');
  await new Promise(setImmediate);
  await h.elements['.cell-acquire'].onclick();
  assert.deepEqual(boxes.map(b=>b.checked),[true,false,true]);
  boxes[1].checked=true;
  await h.elements['.cell-save'].onclick();
  assert.equal(h.events.at(-1).value,'A\nB\nC');
});

test('28-minute warning precedes the 30-minute release',async()=>{
  const h=harness();await new Promise(setImmediate);await h.elements['.cell-acquire'].onclick();
  h.setTime(28*60000+1);await h.intervals.find(x=>x.ms===30000).fn();
  assert.match(h.notice.textContent,/閒置提醒/);assert.equal(h.events.at(-1).action,'renew');
  h.setTime(30*60000);await h.intervals.find(x=>x.ms===30000).fn();
  assert.equal(h.events.at(-1).action,'release');
});
