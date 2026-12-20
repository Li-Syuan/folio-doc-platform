const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("inbox refreshes the overdue badge and removes revoked tasks", async () => {
  const alert = {};
  const list = {replaceChildren(...items){ this.items=items; }};
  const document = {
    getElementById(id){ return id==="task-list"?list:alert; },
    createElement(){ return {append(...items){ this.items=items; }}; },
  };
  let tasks=[{title:"PO",stage:"會簽",principal:"qa",overdue:true,due:"16:04",reminders:1,url:"/forms/test/"}];
  let refresh;
  vm.runInNewContext(fs.readFileSync("static/tasks.js","utf8"),{
    document,fetch:async()=>({ok:true,json:async()=>({tasks})}),
    setInterval(fn,delay){assert.equal(delay,30000);refresh=fn;}
  });
  await new Promise(setImmediate);
  assert.match(alert.textContent,/逾期 1 件/);
  assert.match(list.items[0].items[1].textContent,/催簽 1 次/);
  assert.equal(list.items[0].href,"/forms/test/");
  tasks=[];
  await refresh();
  assert.equal(alert.hidden,true);
  assert.equal(list.items.length,0);
});
