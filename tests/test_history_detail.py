"""History dialog behavior with a small DOM stub; no server or user data."""
import shutil
import subprocess
import unittest
from pathlib import Path


class HistoryDetailFrontendTests(unittest.TestCase):
    def test_history_dialog_and_existing_actions(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        root = Path(__file__).resolve().parents[1]
        script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
class Element {
  constructor(tag='div') { this.tag=tag; this.children=[]; this.listeners={}; this.dataset={}; this.hidden=false; this.open=false; this.removed=false; this.className=''; this.textContent=''; this.classList={toggle(){}}; }
  addEventListener(name, fn) { this.listeners[name]=fn; }
  setAttribute(name, value) { this[name]=value; }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children=children; }
  querySelector(selector) { return selector==='.history-card' ? this.children.find(x=>x.className==='history-card'&&!x.removed) : null; }
  remove() { this.removed=true; }
  showModal() { this.open=true; }
  close() { this.open=false; this.listeners.close?.(); }
  set innerHTML(value) { this.children=[]; }
}
const nodes={}; const document={querySelector(selector){return nodes[selector] ||= new Element()},createElement(tag){return new Element(tag)},createDocumentFragment(){return new Element('fragment')}};
let copied='', calls=[], pending=[], failDetail=false; const id='a'.repeat(32), other='b'.repeat(32);
const record=(generation_id, legacy=false)=>({generation_id,created_at:'2026-11-25T00:00:00Z',images:[1,2,3,4].map(i=>`/api/generated-images/${generation_id}_${i}.png`),xiaohongshu_titles:legacy?[]:['标题一','标题二'],xiaohongshu_content:legacy?'':'正文',wechat_copy:legacy?'':'朋友圈',marketing:legacy?{xiaohongshu_titles:['旧标题一','旧标题二'],xiaohongshu_content:'旧正文',moments_copy:'旧朋友圈',internal_key:{secret:true}}:{xiaohongshu_titles:['重复标题'],internal_key:{secret:true}}});
const response=(generation)=>({status:200,ok:true,json:async()=>({success:true,generation})});
const fetch=(url,options={})=>{calls.push([url,options.method||'GET']); if(url==='/api/me')return Promise.resolve({ok:true,json:async()=>({success:true,user:{}})}); if(url==='/api/generations')return Promise.resolve({ok:true,json:async()=>({success:true,generations:[record(id),record(other)]})}); if(options.method==='DELETE')return Promise.resolve({status:200,ok:true,json:async()=>({success:true})}); if(failDetail)return Promise.resolve({status:502,ok:false,json:async()=>({detail:'加载失败'})}); return new Promise(resolve=>pending.push({url,resolve}));};
const window={scrollY:240,scrollTo(x,y){this.scrollY=y},confirm:()=>true,location:{href:''},setTimeout};
const navigator={clipboard:{async writeText(text){copied=text}}};
const context=vm.createContext({document,window,navigator,fetch,console,URL,FormData,AbortController,Intl,setTimeout});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
const all=(node)=>[node,...node.children.flatMap(all)];
(async()=>{
  await context.loadGenerationHistory();
  const list=nodes['#history-list'], dialog=nodes['#history-detail'], content=nodes['#history-detail-content'];
  const cards=list.children.filter(x=>x.className==='history-card'); assert.equal(cards.length,2);
  assert.equal(calls.filter(([url])=>url.includes('/api/generations/')).length,0);
  assert.equal(cards[0].children[1].children.length,4);
  assert.equal(cards[0].listeners.click,undefined); assert.equal(cards[0].listeners.keydown,undefined);
  assert.equal(cards[0].children[1].children[0].listeners.click,undefined);
  const actions=cards[0].children[0].children[1]; const view=actions.children[0], remove=actions.children[1];
  assert.equal(view.textContent,'查看详情'); assert.equal(remove.textContent,'删除');
  view.listeners.click({stopPropagation(){}}); await tick();
  assert(dialog.open); assert.equal(pending.length,1);
  view.listeners.click({stopPropagation(){}}); await tick(); assert.equal(pending.length,1);
  pending.shift().resolve(response(record(id))); await tick();
  const first=all(content); const terms=first.filter(x=>x.tag==='dt').map(x=>x.textContent);
  assert.equal(first.filter(x=>x.tag==='img').length,4);
  assert.deepEqual(terms,['小红书标题','小红书正文','朋友圈文案']);
  assert(first.some(x=>x.tag==='dd'&&x.textContent==='标题一\n标题二'));
  assert(!first.some(x=>x.textContent==='internal_key'||x.textContent.includes('重复标题')));
  const copy=first.find(x=>x.className==='copy-button'); copy.listeners.click(); await tick(); assert.equal(copied,'标题一\n标题二');
  // A slow earlier request cannot replace the newer record.
  context.loadGenerationDetail(id,true); await tick(); context.loadGenerationDetail(other); await tick();
  assert.equal(pending.length,2); pending[1].resolve(response(record(other,true))); await tick();
  pending[0].resolve({status:401,ok:false,json:async()=>({})}); await tick();
  assert.equal(window.location.href,'');
  pending.splice(0,2);
  const latest=all(content); assert(latest.some(x=>x.tag==='dd'&&x.textContent==='旧标题一\n旧标题二'));
  assert(latest.some(x=>x.tag==='dd'&&x.textContent==='旧朋友圈'));
  assert(!latest.some(x=>x.tag==='dd'&&x.textContent==='标题一\n标题二'));
  assert.deepEqual(latest.filter(x=>x.tag==='dt').map(x=>x.textContent),terms);
  const malformed=all(context.createHistoryMarketing({xiaohongshu_titles:'[broken]',wechat_copy:'{"raw":1}',marketing:{moments_copy:'有效朋友圈'}}));
  assert.deepEqual(malformed.filter(x=>x.tag==='dt').map(x=>x.textContent),['朋友圈文案']);
  assert(malformed.some(x=>x.tag==='dd'&&x.textContent==='有效朋友圈'));
  context.loadGenerationDetail(id); await tick(); assert.equal(pending.length,1);
  nodes['#history-detail-close'].listeners.click(); assert(!dialog.open); assert.equal(window.scrollY,240);
  pending.shift().resolve(response(record(id))); await tick(); assert.equal(content.children.length,0); assert(dialog.hidden);
  failDetail=true; context.loadGenerationDetail(id); await tick(); assert(all(content).some(x=>x.textContent==='重新加载详情'));
  failDetail=false; all(content).find(x=>x.textContent==='重新加载详情').listeners.click(); await tick();
  pending.shift().resolve(response(record(id))); await tick(); assert(all(content).some(x=>x.tag==='img'));
  dialog.close(); remove.listeners.click({stopPropagation(){}}); await tick(); assert(cards[0].removed);
  await context.loadGenerationHistory(); assert(!dialog.open); assert.equal(content.children.length,0);
  assert.equal(calls.filter(([url,method])=>url==='/api/generations/'+id&&method==='GET').length,5);
  assert.equal(calls.filter(([url,method])=>url==='/api/generations/'+id&&method==='DELETE').length,1);
  const html=fs.readFileSync(process.argv[2],'utf8'); assert(html.includes('<dialog id="history-detail"')); assert(html.includes('app_auth.js?v=history-detail-1')); assert(html.includes('style.css?v=history-detail-1'));
  console.log('history dialog, copy, switching, close, retry, delete, refresh: PASS');
})().catch(error=>{console.error(error);process.exitCode=1});
"""
        result = subprocess.run(
            [node, "-e", script, str(root / "frontend/app_auth.js"), str(root / "frontend/index_auth.html")],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
