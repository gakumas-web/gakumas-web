import {test} from 'node:test';
import assert from 'node:assert/strict';
import {features} from '../application/features.mjs';
import {contestEngineMap} from '../domain/contest-engine-map.mjs';
import {createContestWorkerClient} from '../application/contest-worker-client.mjs';
import {startContestSimulation} from '../application/contest-simulation-client.mjs';
import {startContestMultiplierPreview} from '../application/contest-multiplier-preview.mjs';
import {startContestCompatibilityAudit} from '../application/contest-optimization-client.mjs';

const actual=contestEngineMap.source.effectsSha256;
const other=(actual[0]==='0'?'1':'0')+actual.slice(1);
const mismatch={type:'error',code:'contest_engine_version_mismatch',details:[]};
function replace(t,target,key,value){
  const original=Object.getOwnPropertyDescriptor(target,key);
  t.after(()=>original?Object.defineProperty(target,key,original):delete target[key]);
  target[key]=value;
}

test('正式模拟分批与汇总、倍率和反推、搜索校验与会话均携带页面身份',async t=>{
  replace(t,features,'contestEffectsSha256',other);
  const sent=[];
  replace(t,globalThis,'Worker',class {
    postMessage(data){sent.push(data);queueMicrotask(()=>this.onmessage({data:{type:'result',result:{}}}));}
    terminate(){}
  });
  const request={cards:[]},preview={stage:{decks:[],curve:[]},params:{vocal:100},supportCards:[]};
  await startContestSimulation(request,{runs:33}).promise;
  await startContestMultiplierPreview(preview).promise;
  await startContestMultiplierPreview(preview,{suggestParameters:true}).promise;
  await startContestCompatibilityAudit([]).promise;
  const client=createContestWorkerClient();
  for(const mode of ['batch-scores','session-start','session-advance','session-finish'])await client.run({mode,request});
  client.cancel();
  assert.deepEqual(sent.map(message=>message.mode),['simulation-batch','simulation-batch','simulation-finish','multipliers','suggest-parameters','optimization-validate','batch-scores','session-start','session-advance','session-finish']);
  for(const message of sent)assert.equal(message.contestEffectsSha256,other);
  assert.deepEqual(request,{cards:[]});
});

test('Worker 按实际映射拦截错配，不运行候选校验、访问会话或返回逐项不支持',async t=>{
  const messages=[];
  replace(t,globalThis,'self',{postMessage:message=>messages.push(message)});
  await import('../application/contest-simulation-worker.mjs');
  const send=async data=>{await self.onmessage({data});return messages.splice(0);};
  const check={mode:'optimization-validate',options:[]};
  const success=[{type:'result',result:{supported:[],unsupported:[]}}];
  assert.deepEqual(await send(check),success);
  assert.deepEqual(await send({...check,contestEffectsSha256:actual}),success);
  // 模拟构建标识恰好与页面相同，但 Worker 实际载入另一份映射。
  replace(t,features,'contestEffectsSha256',other);
  assert.deepEqual(await send(check),[mismatch]);
  for(const mode of ['optimization-validate','multipliers','suggest-parameters','simulation-batch','simulation-finish','session-start','session-advance','session-finish','batch-scores','batch-card-effects','scores','card-effects','simulation']){
    assert.deepEqual(await send({mode,contestEffectsSha256:other,options:Array(705).fill(null)}),[mismatch],mode);
  }
});
