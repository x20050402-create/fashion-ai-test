"""Offline DOM behavior. Model text is always rendered as text, never HTML."""
from pathlib import Path
import shutil
import subprocess
import unittest


class InspectionFrontendTests(unittest.TestCase):
    def test_report_states_polling_retry_identity_and_safe_text(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js unavailable')
        root = Path(__file__).resolve().parents[1]
        script = r'''
const assert = require('assert'), fs = require('fs'), vm = require('vm');
class Element {
  constructor(tag) { this.tag=tag; this.children=[]; this.listeners={}; this.textContent=''; this.className=''; }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.children.push(item); return item; }
  replaceChildren(...items) { this.children=items; }
  addEventListener(name,fn) { this.listeners[name]=fn; }
  setAttribute(name,value) { this[name]=value; }
  set innerHTML(value) { throw Error('HTML injection forbidden'); }
}
const all=node=>[node,...node.children.flatMap(all)], text=node=>all(node).map(x=>x.textContent).join('\n');
const document={createElement:tag=>new Element(tag)};
const gid='a'.repeat(32), calls=[], timers=new Map(); let nextTimer=0, confirms=0, reply, delayed=null;
const window={location:{href:''},confirm(){confirms++;return true},setTimeout(fn){const id=++nextTimer;timers.set(id,fn);return id},clearTimeout(id){timers.delete(id)}};
const response=data=>({status:200,ok:true,json:async()=>data});
const fetch=(url,options={})=>{ calls.push({url,options}); if(delayed) return delayed(); if(options.method==='POST')return Promise.resolve(response({success:true})); return Promise.resolve(response(reply)); };
const context=vm.createContext({window,document,fetch,AbortController,console,Set});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
const makeRow=(status)=>({inspection_id:'inspection-test',generation_id:gid,state_version:4,inspection_status:status,report:null,can_retry:false});
function makeReport(status) {
 const check={priority:'P0',severity:'MAJOR',status:'REVIEW',reason:'<img src=x onerror=alert(1)>',location:'胸前',location_uncertain:true,confidence_level:'UNKNOWN',evidence:[{source_id:'original_front',visible:true,detail:'原图证据'},{source_id:'model_reference',visible:false,detail:'文字体型要求'}]};
 return {overall_status:status,product_authenticity_status:'REVIEW',inspection_summary:'合成测试结果',available_sources:['original_front','image_1','image_2','image_3','image_4'],missing_sources:['garment_lock','model_reference','original_back'],manual_review_required:true,detected_issues:[check],image_results:[1,2,3,4].map(i=>({image_index:i,status:'REVIEW',product_authenticity_status:'REVIEW',photography_quality_status:'PASS',checks:[check]})),cross_image_results:[check]};
}
(async()=>{
 const host=new Element('div');
 reply={success:true,enabled:true,pending_discovery:true,inspection:null};
 let stop=window.PhotographyInspection.mount(host,gid); await tick();
 let panel=host.children[0]; assert(text(panel).includes('正在安排质检')); assert.equal(timers.size,1);
 reply={success:true,enabled:true,inspection:makeRow('RUNNING')};
 const [id,fn]=[...timers][0]; timers.delete(id); fn(); await tick();
 assert(text(panel).includes('质检进行中')); assert.equal(timers.size,1);
 stop(); assert.equal(timers.size,0);
 for(const [status,label] of [['PASS','通过'],['WARNING','轻微问题'],['FAIL','发现问题'],['REVIEW','待人工复核']]) {
   const row={...makeRow('COMPLETED'),report:makeReport(status)};
   reply={success:true,enabled:true,inspection:row};
   const target=new Element('div'); stop=window.PhotographyInspection.mount(target,gid); await tick();
   panel=target.children[0]; assert(text(panel).includes(label)); assert(text(panel).includes('人工复核清单'));
   assert(text(panel).includes('<img src=x onerror=alert(1)>')); assert(!all(panel).some(x=>x.tag==='img'));
   assert(text(panel).includes('本次实际送入质检的资料')); assert(text(panel).includes('商品正面原图'));
   assert(text(panel).includes('商品保护资料')); assert(text(panel).includes('模特体型描述'));
   assert(text(panel).includes('位置不确定')); assert(text(panel).includes('原图证据'));
   assert(text(panel).includes('依据：模特体型描述 — 文字体型要求'));
   assert(!text(panel).includes('模特体型描述（不可见）'));
   const links=all(panel).filter(x=>x.tag==='a'); assert.equal(links.length,1); assert.equal(links[0].href,`/api/generations/${gid}/originals/front`);
   assert.equal(all(panel).filter(x=>x.tag==='summary'&&/^图[1-4]/.test(x.textContent)).length,4);
   assert.equal(timers.size,0); stop();
 }
 const scoped=makeReport('PASS'); scoped.manual_review_required=false; scoped.detected_issues=[];
 scoped.coverage_notes=[{source_id:'photography_plan',reason:'未保存摄影规划，本次未核对背景是否符合规划。'}];
 scoped.image_results=scoped.image_results.map((image,i)=>({...image,status:'PASS',checks:[
   {status:'PASS'}, {status:i===1?'NOT_APPLICABLE':'NOT_CHECKED',reason:i===1?'背面面部不适用':'未核对背景规划'}]}));
 reply={success:true,enabled:false,inspection:{...makeRow('COMPLETED'),report:scoped}};
 const scopedHost=new Element('div'); stop=window.PhotographyInspection.mount(scopedHost,gid); await tick();
 assert(text(scopedHost).includes('检查范围说明')); assert(text(scopedHost).includes('不计入人工复核'));
 assert(!text(scopedHost).includes('人工复核清单'));
 assert(text(scopedHost).includes('不适用：背面面部不适用')); assert(text(scopedHost).includes('未检查：未核对背景规划'));
 assert.equal(all(scopedHost).filter(x=>x.tag==='summary'&&/^图[1-4]/.test(x.textContent)).length,4); stop();
 const error={...makeRow('ERROR'),can_retry:true,error_code:'CALL_OUTCOME_UNKNOWN'};
 reply={success:true,enabled:true,inspection:error};
 const errorHost=new Element('div'); stop=window.PhotographyInspection.mount(errorHost,gid); await tick(); panel=errorHost.children[0];
 assert(text(panel).includes('不能据此判定图片不合格')); assert(text(panel).includes('可能已产生模型费用'));
 const retry=all(panel).find(x=>x.textContent==='重试质检');
 reply={success:true,enabled:true,inspection:makeRow('PENDING')};
 retry.listeners.click(); retry.listeners.click(); await tick(); await tick();
 const posts=calls.filter(x=>x.options.method==='POST'); assert.equal(posts.length,1); assert.equal(confirms,1);
 assert.deepEqual(JSON.parse(posts[0].options.body),{inspection_id:'inspection-test',state_version:4});
 assert(text(panel).includes('质检排队中')); stop();
 reply={success:true,enabled:false,inspection:makeRow('PENDING')};
 const paused=new Element('div'); stop=window.PhotographyInspection.mount(paused,gid); await tick();
 assert(text(paused).includes('质检暂未运行')); assert.equal(timers.size,0); stop();
 reply={success:true,enabled:false,inspection:null};
 const absent=new Element('div'); stop=window.PhotographyInspection.mount(absent,gid); await tick(); assert(text(absent).includes('尚无质检报告')); stop();
 reply={success:true,enabled:true,inspection:{...makeRow('COMPLETED'),generation_id:'b'.repeat(32),report:makeReport('PASS')}};
 const wrong=new Element('div'); stop=window.PhotographyInspection.mount(wrong,gid); await tick(); assert(text(wrong).includes('暂时无法加载')); stop();
 let resolve; delayed=()=>new Promise(done=>{resolve=done});
 const closed=new Element('div'); stop=window.PhotographyInspection.mount(closed,gid); const before=text(closed); stop();
 resolve(response({success:true,enabled:true,inspection:{...makeRow('COMPLETED'),report:makeReport('PASS')}})); await tick();
 assert.equal(text(closed),before); assert.equal(timers.size,0);
 assert(calls.every(x=>x.url.startsWith(`/api/generations/${gid}/inspection`)));
 const count=calls.length; window.PhotographyInspection.mount(new Element('div'),'../foreign'); assert.equal(calls.length,count);
 assert(calls.at(-1).options.signal.aborted);
 console.log('Inspection states, 4 images, evidence, safe text, polling, retry, close and identity: PASS');
})().catch(error=>{console.error(error);process.exitCode=1});
'''
        result = subprocess.run([node, '-e', script, str(root / 'frontend/inspection.js')], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
